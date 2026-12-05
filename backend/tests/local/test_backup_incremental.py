"""Incremental backup container and materialisation tests.

All data, photos, passwords and paths are synthetic and created under the
test temporary root.  No product data, credential store or real backup is read.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import threading
import unittest
import uuid
import zipfile
from pathlib import Path

from sqlalchemy import select, text

from app.local import (
    backup_format,
    backup_incremental,
    backup_snapshot,
    observation_assets,
    observation_service,
    profile_service,
)
from app.local.models import LocalObservationAsset, LocalProfile
from app.local.normalize import normalize_initialization
from tests.local.support import LocalTestCase, initialize_body


class IncrementalBackupCase(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = self.make_runtime()
        self.session = self.runtime.session()
        profile_service.initialize(
            self.session, normalize_initialization(**initialize_body())
        )
        self.session.commit()
        self.profile = self.session.scalars(select(LocalProfile)).one()

    def tearDown(self) -> None:
        self.session.close()
        super().tearDown()
        self.doCleanups()

    def service(self):
        return backup_snapshot.SnapshotService(
            self.runtime,
            app_version="0.1.0-incremental-test",
            source_identity={"commit": "test", "tree": "incremental-tree"},
        )

    def full(
        self,
        name: str,
        password: str | None = None,
        *,
        ai_portable: dict | None = None,
    ) -> Path:
        path = self.tmp_root / name
        kwargs = {}
        if ai_portable is not None:
            kwargs["ai_portable"] = ai_portable
        self.service().create(
            path,
            password=password,
            cancel=threading.Event(),
            **kwargs,
        )
        return path

    def observation(self, day: str = "2026-09-15") -> str:
        result = observation_service.create_observation(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            record_type="public",
            payload={
                "observation_date": day,
                "subjects": [{"name": "小明"}],
                "environment": "积木区",
            },
        )
        return result["observation_id"]

    def photo(self, observation_id: str, color) -> str:
        current = observation_service.read_current(
            self.session,
            profile_id=self.profile.id,
            observation_id=observation_id,
        )
        result = observation_assets.import_asset(
            self.session,
            self.runtime,
            profile_id=self.profile.id,
            observation_id=observation_id,
            request_id=str(uuid.uuid4()),
            expected_revision=current["revision"],
            stream=io.BytesIO(_jpeg(color)),
            display_name="观察.jpg",
            caption="观察",
        )
        return result["asset_id"]

    def verify(self, path: Path, password: str | None = None):
        return self.service().verify(
            path, password=password, cancel=threading.Event()
        )

    def identity(self, path: Path, password: str | None = None) -> str:
        return backup_incremental._identity(self.verify(path, password).manifest)


def _jpeg(color):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (48, 32), color).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def _delta_zip(path: Path) -> zipfile.ZipFile:
    parsed, _meta = backup_incremental._read_header_and_meta(path)
    start = 128 + parsed["meta_len"]
    data = path.read_bytes()[start : start + parsed["payload_len"]]
    return zipfile.ZipFile(io.BytesIO(data))


def _ai_section(marker: str) -> dict:
    """A structurally valid sealed section whose payload is not decrypted here."""
    import base64

    raw = marker.encode("utf-8")
    return {
        "kind": "ai-config-v1",
        "format_version": 1,
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": 100_000,
        "salt": base64.b64encode(b"s" * 16).decode("ascii"),
        "nonce": base64.b64encode(b"n" * 12).decode("ascii"),
        "ciphertext": base64.b64encode(raw).decode("ascii"),
    }


class IncrementalBackupTests(IncrementalBackupCase):
    def test_plain_delta_only_carries_changed_photo_and_materialises(self):
        observation_id = self.observation()
        first_photo = self.photo(observation_id, (200, 30, 30))
        first = self.full("full-1.kgmbackup")
        second_photo = self.photo(observation_id, (30, 200, 30))
        second = self.full("full-2.kgmbackup")

        self.assertIsNone(backup_incremental.inspect_incremental(first))
        delta = self.tmp_root / "delta-1.kgmbackup"
        result = backup_incremental.create_incremental(
            self.service(),
            first,
            second,
            delta,
            parent_name=first.name,
            password=None,
            cancel=threading.Event(),
        )
        self.assertEqual(result["parent_name"], first.name)
        info = backup_incremental.inspect_incremental(delta)
        self.assertEqual(info["encrypted"], False)
        self.assertEqual(backup_incremental.read_parent(delta), first.name)

        with _delta_zip(delta) as archive:
            names = set(archive.namelist())
            self.assertIn("delta.json", names)
            self.assertNotIn("db/kindergarten.db", names)
            self.assertTrue(any(name.startswith("db/pages/") for name in names))
            changed_rel = f"observations/assets/{observation_id}/{second_photo}/original.jpg"
            unchanged_rel = f"observations/assets/{observation_id}/{first_photo}/original.jpg"
            self.assertIn(f"resources/{changed_rel}", names)
            self.assertNotIn(f"resources/{unchanged_rel}", names)

        rebuilt = self.tmp_root / "rebuilt-2.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(),
            first,
            delta,
            rebuilt,
            password=None,
            cancel=threading.Event(),
        )
        verified = self.verify(rebuilt)
        self.assertEqual(
            backup_incremental._identity(verified.manifest),
            result["current_identity"],
        )
        self.assertTrue(
            (verified.resources_root / changed_rel).is_file()
        )
        self.assertTrue(
            (verified.resources_root / unchanged_rel).is_file()
        )

    def test_portable_ai_section_is_refused_in_a_plaintext_package(self):
        with self.assertRaises(backup_format.BackupFormatError) as caught:
            self.full(
                "plaintext-portable.kgmbackup",
                None,
                ai_portable=_ai_section("must-not-leak"),
            )
        self.assertEqual(
            caught.exception.code, "AI_PORTABLE_PASSWORD_REQUIRED"
        )

    def test_encrypted_incremental_keeps_the_current_portable_ai_section(self):
        """A scheduled WebDAV chain must not drop the opted-in AI key.

        The delta stores the *new* full manifest, so materialising the head
        must reproduce the key section sealed for this point, never the
        predecessor's stale section.
        """
        password = "synthetic-chain-password"
        first_section = _ai_section("first-key")
        second_section = _ai_section("second-key")
        first = self.full(
            "portable-full-1.kgmbackup",
            password,
            ai_portable=first_section,
        )
        self.observation("2026-09-16")
        second = self.full(
            "portable-full-2.kgmbackup",
            password,
            ai_portable=second_section,
        )
        delta = self.tmp_root / "portable-delta.kgmbackup"
        result = backup_incremental.create_incremental(
            self.service(),
            first,
            second,
            delta,
            parent_name=first.name,
            password=password,
            cancel=threading.Event(),
        )
        rebuilt = self.tmp_root / "portable-rebuilt.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(),
            first,
            delta,
            rebuilt,
            password=password,
            cancel=threading.Event(),
        )
        verified = self.verify(rebuilt, password)
        self.assertEqual(
            backup_incremental._identity(verified.manifest),
            result["current_identity"],
        )
        self.assertEqual(verified.manifest["ai_portable"], second_section)

    def test_identical_database_is_not_repeated(self):
        observation_id = self.observation()
        self.photo(observation_id, (20, 30, 40))
        first = self.full("same-1.kgmbackup")
        second = self.full("same-2.kgmbackup")
        delta = self.tmp_root / "same-d.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), first, second, delta,
            parent_name=first.name, password=None, cancel=threading.Event(),
        )
        with _delta_zip(delta) as archive:
            names = set(archive.namelist())
            self.assertNotIn("db/kindergarten.db", names)
            self.assertFalse(any(name.startswith("db/pages/") for name in names))
            payload = json.loads(archive.read("delta.json"))
            self.assertEqual(payload["database_delta"]["kind"], "sqlite-pages")
            self.assertEqual(payload["database_delta"]["changed"], [])
        rebuilt = self.tmp_root / "same-rebuilt.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(), first, delta, rebuilt,
            password=None, cancel=threading.Event(),
        )
        self.assertEqual(self.identity(rebuilt), self.identity(second))

    def test_large_database_small_change_stores_pages_not_whole_db(self):
        # Grow an existing trusted table (never create a new table: the backup
        # validator must keep enforcing the released schema).
        rows = [
            {
                "id": uuid.uuid4().hex[:24],
                "actor": self.profile.id,
                "action": "synthetic_large_row_" + "x" * 24,
                "target_type": "synthetic",
                "target_id": uuid.uuid4().hex[:24],
            }
            for _ in range(12000)
        ]
        self.session.execute(
            text(
                "INSERT INTO local_operation_records "
                "(id, created_at, actor_id, action, target_type, target_id) "
                "VALUES (:id, CURRENT_TIMESTAMP, :actor, :action, :target_type, :target_id)"
            ),
            rows,
        )
        self.session.commit()
        first = self.full("large-1.kgmbackup")
        self.session.execute(
            text("UPDATE local_profile SET display_name = :name WHERE id = :id"),
            {"name": "小改后的教师名", "id": self.profile.id},
        )
        self.session.commit()
        second = self.full("large-2.kgmbackup")
        delta = self.tmp_root / "large-d.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), first, second, delta,
            parent_name=first.name, password=None, cancel=threading.Event(),
        )
        with _delta_zip(delta) as archive:
            names = set(archive.namelist())
            self.assertNotIn("db/kindergarten.db", names)
            pages = [name for name in names if name.startswith("db/pages/")]
            self.assertGreaterEqual(len(pages), 1)
            self.assertLessEqual(len(pages), 16, "a small text edit touches only a few SQLite pages")
        db_bytes = int(self.verify(second).manifest["database"]["bytes"])
        self.assertLess(delta.stat().st_size, db_bytes, "delta must not repeat the full database")
        rebuilt = self.tmp_root / "large-rebuilt.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(), first, delta, rebuilt,
            password=None, cancel=threading.Event(),
        )
        verified = self.verify(rebuilt)
        self.assertEqual(
            backup_incremental._identity(verified.manifest),
            backup_incremental._identity(self.verify(second).manifest),
        )

    def test_database_page_delta_extends_and_truncates(self):
        first = self.full("pages-1.kgmbackup")
        rows = [
            {
                "id": uuid.uuid4().hex[:24],
                "actor": self.profile.id,
                "action": "synthetic_page_growth_" + "y" * 20,
                "target_type": "synthetic",
                "target_id": uuid.uuid4().hex[:24],
            }
            for _ in range(4000)
        ]
        self.session.execute(
            text(
                "INSERT INTO local_operation_records "
                "(id, created_at, actor_id, action, target_type, target_id) "
                "VALUES (:id, CURRENT_TIMESTAMP, :actor, :action, :target_type, :target_id)"
            ),
            rows,
        )
        self.session.commit()
        second = self.full("pages-2.kgmbackup")
        delta_up = self.tmp_root / "pages-up.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), first, second, delta_up,
            parent_name=first.name, password=None, cancel=threading.Event(),
        )
        with _delta_zip(delta_up) as archive:
            payload = json.loads(archive.read("delta.json"))
            self.assertGreater(
                payload["database_delta"]["after_pages"],
                payload["database_delta"]["before"]["bytes"]
                // payload["database_delta"]["page_size"],
            )
        rebuilt_up = self.tmp_root / "pages-up-full.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(), first, delta_up, rebuilt_up,
            password=None, cancel=threading.Event(),
        )
        self.assertEqual(self.identity(rebuilt_up), self.identity(second))

        self.session.execute(
            text(
                "DELETE FROM local_operation_records WHERE action LIKE "
                "'synthetic_page_growth_%'"
            )
        )
        self.session.commit()
        self.session.execute(text("VACUUM"))
        self.session.commit()
        third = self.full("pages-3.kgmbackup")
        delta_down = self.tmp_root / "pages-down.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), second, third, delta_down,
            parent_name=second.name, password=None, cancel=threading.Event(),
        )
        with _delta_zip(delta_down) as archive:
            payload = json.loads(archive.read("delta.json"))
            self.assertLess(
                payload["database_delta"]["after_pages"],
                payload["database_delta"]["before"]["bytes"]
                // payload["database_delta"]["page_size"],
            )
        rebuilt_down = self.tmp_root / "pages-down-full.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(), second, delta_down, rebuilt_down,
            password=None, cancel=threading.Event(),
        )
        self.assertEqual(self.identity(rebuilt_down), self.identity(third))

    def test_encrypted_delta_wrong_password_and_materialisation(self):
        observation_id = self.observation()
        self.photo(observation_id, (100, 100, 200))
        first = self.full("full-e1.kgmbackup", password="pw-incremental")
        self.photo(observation_id, (200, 100, 100))
        second = self.full("full-e2.kgmbackup", password="pw-incremental")
        delta = self.tmp_root / "delta-e.kgmbackup"
        backup_incremental.create_incremental(
            self.service(),
            first,
            second,
            delta,
            parent_name=first.name,
            password="pw-incremental",
            cancel=threading.Event(),
        )
        info = backup_incremental.inspect_incremental(delta)
        self.assertEqual(info["encrypted"], True)
        with self.assertRaises(backup_format.BackupFormatError):
            backup_incremental.read_parent(delta, password="wrong")
        self.assertEqual(
            backup_incremental.read_parent(delta, password="pw-incremental"),
            first.name,
        )
        rebuilt = self.tmp_root / "rebuilt-e.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(),
            first,
            delta,
            rebuilt,
            password="pw-incremental",
            cancel=threading.Event(),
        )
        verified = self.verify(rebuilt, "pw-incremental")
        self.assertEqual(
            backup_incremental._identity(verified.manifest),
            info["current_identity"],
        )

    def test_two_deltas_materialise_from_new_salt_full_parent(self):
        observation_id = self.observation()
        self.photo(observation_id, (10, 20, 30))
        first = self.full("chain-1.kgmbackup")
        self.photo(observation_id, (40, 50, 60))
        second = self.full("chain-2.kgmbackup")
        self.photo(observation_id, (70, 80, 90))
        third = self.full("chain-3.kgmbackup")

        delta1 = self.tmp_root / "chain-d1.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), first, second, delta1,
            parent_name=first.name, password=None, cancel=threading.Event(),
        )
        materialized2 = self.tmp_root / "materialized-2.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(), first, delta1, materialized2,
            password=None, cancel=threading.Event(),
        )
        # The materialised full has a new encryption salt/container, but the
        # same internal identity and must remain a valid parent.
        self.assertEqual(self.identity(materialized2), self.identity(second))

        delta2 = self.tmp_root / "chain-d2.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), materialized2, third, delta2,
            parent_name=materialized2.name, password=None, cancel=threading.Event(),
        )
        rebuilt3 = self.tmp_root / "rebuilt-3.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(), materialized2, delta2, rebuilt3,
            password=None, cancel=threading.Event(),
        )
        self.assertEqual(self.identity(rebuilt3), self.identity(third))

    def test_deleted_photo_is_absent_after_materialisation(self):
        observation_id = self.observation()
        keep = self.photo(observation_id, (10, 100, 10))
        remove = self.photo(observation_id, (100, 10, 10))
        first = self.full("del-1.kgmbackup")
        # The synthetic deletion removes the asset association/row and file so
        # the next full snapshot no longer lists it.  This is test-only direct
        # cleanup; the production remove-photo flow intentionally keeps the
        # historical asset row.
        row = self.session.scalars(
            select(LocalObservationAsset).where(LocalObservationAsset.id == remove)
        ).one()
        path = self.runtime.data_dir.joinpath(*row.relative_path.split("/"))
        path.unlink()
        self.session.execute(text("PRAGMA foreign_keys=OFF"))
        self.session.execute(
            text("DELETE FROM local_observation_draft_photos WHERE asset_id = :id"),
            {"id": remove},
        )
        self.session.execute(
            text("DELETE FROM local_observation_asset_derivatives WHERE asset_id = :id"),
            {"id": remove},
        )
        self.session.execute(
            text("DELETE FROM local_observation_assets WHERE id = :id"),
            {"id": remove},
        )
        self.session.commit()
        self.session.execute(text("PRAGMA foreign_keys=ON"))
        second = self.full("del-2.kgmbackup")
        delta = self.tmp_root / "del-d.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), first, second, delta,
            parent_name=first.name, password=None, cancel=threading.Event(),
        )
        rebuilt = self.tmp_root / "del-rebuilt.kgmbackup"
        backup_incremental.materialize_incremental(
            self.service(), first, delta, rebuilt,
            password=None, cancel=threading.Event(),
        )
        verified = self.verify(rebuilt)
        names = {entry["path"] for entry in verified.manifest["resources"]}
        self.assertTrue(any(keep in name for name in names))
        self.assertFalse(any(remove in name for name in names))

    def test_wrong_parent_truncated_delta_and_corrupt_header_are_refused(self):
        observation_id = self.observation()
        self.photo(observation_id, (1, 2, 3))
        first = self.full("bad-1.kgmbackup")
        self.photo(observation_id, (4, 5, 6))
        second = self.full("bad-2.kgmbackup")
        other = self.full("bad-other.kgmbackup")
        delta = self.tmp_root / "bad-d.kgmbackup"
        backup_incremental.create_incremental(
            self.service(), first, second, delta,
            parent_name=first.name, password=None, cancel=threading.Event(),
        )
        with self.assertRaises(backup_format.BackupFormatError):
            backup_incremental.materialize_incremental(
                self.service(), other, delta,
                self.tmp_root / "bad-out.kgmbackup",
                password=None, cancel=threading.Event(),
            )
        truncated = self.tmp_root / "truncated.kgmbackup"
        truncated.write_bytes(delta.read_bytes()[:-17])
        with self.assertRaises(backup_format.BackupFormatError):
            backup_incremental.materialize_incremental(
                self.service(), first, truncated,
                self.tmp_root / "truncated-out.kgmbackup",
                password=None, cancel=threading.Event(),
            )
        corrupt = self.tmp_root / "corrupt.kgmbackup"
        raw = bytearray(delta.read_bytes())
        raw[70] ^= 0xFF
        corrupt.write_bytes(raw)
        with self.assertRaises(backup_format.BackupFormatError):
            backup_incremental.inspect_incremental(corrupt)


if __name__ == "__main__":
    unittest.main()
