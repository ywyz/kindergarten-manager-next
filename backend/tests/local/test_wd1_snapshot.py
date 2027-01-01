"""WD1 G2 batch 04: snapshot continuity freeze and restore switch phases.

All cases use isolated synthetic archives under pytest temporary roots.  No
real credentials, DPAPI, AI service, WebDAV service, network or product
subprocess is used.  A small in-memory DPAPI token vault is installed only for
the seeded historical-resource fixture.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pytest
from alembic import command as alembic_command
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.local import (
    ai_task_service,
    backup_barrier,
    backup_format,
    backup_fs,
    backup_validate,
    credentials,
    listening_assets,
    listening_history,
    listening_service,
    observation_assets,
    observation_service,
    profile_service,
    reset_service,
)
from app.local.backup_snapshot import (
    SnapshotContinuity,
    SnapshotService,
)
from app.local.base import utc_now
from app.local.migrate import alembic_config, head_revision
from app.local.models import LocalProfile
from app.local.normalize import normalize_initialization
from app.local.restore_service import (
    ContinuitySwitchSink,
    RestoreContinuityTransition,
    RestoreCore,
)
from app.local.restore_types import MaintenanceHooks, RestoreFailure
from app.local.runtime import LocalRuntime
from app.local.sqlite import create_local_engine
from app.local.tx import begin_immediate
from tests.local.backup_fixture_support import (
    seed_existing_runtime,
    validate_fixture,
)

APP_VERSION = "WD1-G2-04-fixed"
SOURCE_IDENTITY = {"fixture": "wd1-g2-batch04"}
NEW_HEAD = "20261231_0031_local_continuity"
OLD_HEAD = "20261201_0030_local_weekly_domain"
EXPECTED_MANIFEST_ROOT = {
    "format_version",
    "snapshot_id",
    "created_at",
    "app_version",
    "database_revision",
    "ai_contracts",
    "database",
    "resources",
    "counts",
    "source_identity",
}


class _Hooks(MaintenanceHooks):
    def wait_host_idle(self, cancel) -> bool:
        return not cancel.is_set()

    def stop_transport(self) -> bool:
        return True


class _CancelAfterIdleHooks(_Hooks):
    def wait_host_idle(self, cancel) -> bool:
        cancel.set()
        return True


class _Crash(BaseException):
    """Uncaught in-process stop used only to leave an installed journal."""


class _LedgerFailure(RuntimeError):
    code = "TEST_LEDGER_FAILURE"


class _FakeLedger:
    """Small reference implementation of the batch-05 switch seam.

    It models only generation / pending truth; it deliberately never turns a
    transition's F/N or package path into upload coverage time or K.
    """

    def __init__(self) -> None:
        self.events: list[tuple[str, RestoreContinuityTransition, str | None]] = []
        self.generation = 1
        self.pending = False
        self.quarantined: dict | None = None
        self.coverage: dict | None = None
        self.adopted: RestoreContinuityTransition | None = None
        self.upload_success_time: str | None = None
        self.fail: dict[str, int] = {}
        self.commit_entered: threading.Event | None = None
        self.commit_resume: threading.Event | None = None

    def _maybe_fail(self, name: str) -> None:
        remaining = self.fail.get(name, 0)
        if remaining:
            self.fail[name] = remaining - 1
            raise _LedgerFailure(name)

    def block_commit(self) -> tuple[threading.Event, threading.Event]:
        self.commit_entered = threading.Event()
        self.commit_resume = threading.Event()
        return self.commit_entered, self.commit_resume

    def restore_pending(self, transition: RestoreContinuityTransition) -> None:
        self.events.append(("pending", transition, None))
        self._maybe_fail("restore_pending")
        self.pending = True
        self.quarantined = self.coverage
        self.coverage = None

    def restore_installed(self, transition: RestoreContinuityTransition) -> None:
        self.events.append(("installed", transition, None))
        self._maybe_fail("restore_installed")

    def restore_reopened(self, transition: RestoreContinuityTransition) -> None:
        self.events.append(("reopened", transition, None))
        self._maybe_fail("restore_reopened")

    def restore_committed(self, transition: RestoreContinuityTransition) -> None:
        self.events.append(("committed", transition, None))
        if self.commit_entered is not None and not self.commit_entered.is_set():
            self.commit_entered.set()
            assert self.commit_resume is not None
            assert self.commit_resume.wait(15.0), "commit resume timeout"
        self._maybe_fail("restore_committed")
        if not self.pending:
            raise RuntimeError("commit without pending restore")
        self.generation += 1
        self.pending = False
        self.quarantined = None
        self.adopted = transition
        # Adoption and restore never fabricate upload proof or K.
        self.coverage = None

    def restore_failed(
        self,
        transition: RestoreContinuityTransition,
        outcome: str,
    ) -> None:
        self.events.append(("failed", transition, outcome))
        self._maybe_fail("restore_failed")
        if outcome in ("rolled_back", "failed_keep_old", "canceled"):
            self.pending = False
            self.coverage = self.quarantined
            self.quarantined = None
        else:
            self.pending = True

    def names(self) -> list[str]:
        return [item[0] for item in self.events]


def _runtime(root: Path, name: str = "data") -> LocalRuntime:
    runtime = LocalRuntime(
        root / name, credential_root=root / (name + "-cred")
    )
    runtime.prepare()
    return runtime


def _initialize(
    runtime: LocalRuntime,
    *,
    request_id: str = "88888888-8888-4888-8888-888888888888",
    display_name: str = "WD1 批04 教师",
) -> str:
    session = runtime.session()
    try:
        profile_service.initialize(
            session,
            normalize_initialization(
                request_id=request_id,
                display_name=display_name,
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date="2026-09-07",
                end_date="2026-10-30",
                school_name="WD1 合成幼儿园",
            ),
            as_of_date=date(2026, 9, 8),
        )
        session.commit()
        return session.query(LocalProfile.id).scalar()
    finally:
        session.close()


def _set_display(runtime: LocalRuntime, value: str) -> None:
    session = runtime.session()
    try:
        begin_immediate(session)
        profile = session.scalars(select(LocalProfile)).one()
        profile.display_name = value
        session.commit()
    finally:
        session.close()


def _state(db_path: Path) -> dict:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT profile_id, lineage_id, change_seq FROM local_continuity_state"
        ).fetchone()
        assert row is not None
        return {
            "profile_id": row[0],
            "lineage_id": row[1],
            "change_seq": row[2],
        }
    finally:
        connection.close()


def _display(db_path: Path) -> str | None:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT display_name FROM local_profile WHERE singleton=1"
        ).fetchone()
        return None if row is None else str(row[0])
    finally:
        connection.close()


def _snapshot_service(runtime: LocalRuntime) -> SnapshotService:
    return SnapshotService(
        runtime,
        app_version=APP_VERSION,
        source_identity=dict(SOURCE_IDENTITY),
    )


def _snapshot(
    runtime: LocalRuntime,
    path: Path,
    *,
    password: str | None = None,
):
    return _snapshot_service(runtime).create(
        path,
        password=password,
        cancel=threading.Event(),
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _jpeg_bytes(color: tuple[int, int, int] = (40, 140, 210)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (48, 36), color).save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def _install_memory_dpapi(monkeypatch) -> None:
    vault: dict[bytes, bytes] = {}

    def protect(plaintext: bytes, *_args, **_kwargs) -> bytes:
        token = b"wd1-04-test-" + os.urandom(32)
        vault[token] = bytes(plaintext)
        return token

    def unprotect(token: bytes, *_args, **_kwargs) -> bytes:
        return vault[bytes(token)]

    monkeypatch.setattr(credentials, "_dpapi_protect", protect)
    monkeypatch.setattr(credentials, "_dpapi_unprotect", unprotect)


def _preview_prepare(core: RestoreCore, package: Path, *, password=None):
    operation_id = uuid.uuid4().hex
    preview = core.preview(
        package,
        password,
        operation_id=operation_id,
        cancel=threading.Event(),
    )
    prepared = core.prepare(preview, cancel=threading.Event())
    return operation_id, preview, prepared


def _make_observation_and_listening_history(runtime: LocalRuntime) -> dict:
    session = runtime.session()
    try:
        profile = session.scalars(select(LocalProfile)).one()
        created = observation_service.create_observation(
            session,
            profile_id=profile.id,
            request_id=str(uuid.uuid4()),
            record_type="public",
            payload={
                "observation_date": "2026-09-15",
                "subjects": [{"name": "历史资源幼儿"}],
                "environment": "积木区",
            },
        )
        observation_id = created["observation_id"]
        current = observation_service.read_current(
            session,
            profile_id=profile.id,
            observation_id=observation_id,
        )
        imported = observation_assets.import_asset(
            session,
            runtime,
            profile_id=profile.id,
            observation_id=observation_id,
            request_id=str(uuid.uuid4()),
            expected_revision=current["revision"],
            stream=io.BytesIO(_jpeg_bytes()),
            display_name="history.jpg",
            caption="历史图",
        )
        saved = observation_service.save_observation(
            session,
            profile_id=profile.id,
            observation_id=observation_id,
            request_id=str(uuid.uuid4()),
            expected_revision=imported["revision"],
            payload={},
            photos=[{"asset_id": imported["asset_id"], "caption": "历史图"}],
            save_reason="manual",
        )
        observation_assets.remove_photo(
            session,
            profile_id=profile.id,
            observation_id=observation_id,
            request_id=str(uuid.uuid4()),
            expected_revision=saved["revision"],
            asset_id=imported["asset_id"],
        )
        observation_asset_id = imported["asset_id"]

        term = session.execute(
            text("SELECT id FROM local_terms LIMIT 1")
        ).scalar_one()
        record = listening_service.create_record(
            session,
            profile_id=profile.id,
            request_id=str(uuid.uuid4()),
            term_id=term,
            child_name="历史资源幼儿",
        )
        record_id = record["record_id"]
        detail = listening_service.read_record(
            session, profile_id=profile.id, record_id=record_id
        )
        group_id = detail["domains"][0]["groups"][0]["group_id"]
        listening_assets.import_group_photo(
            session,
            runtime,
            profile_id=profile.id,
            record_id=record_id,
            domain="health",
            group_id=group_id,
            request_id=str(uuid.uuid4()),
            expected_revision=1,
            stream=io.BytesIO(_jpeg_bytes((210, 130, 40))),
            display_name="listening-history.jpg",
        )
        detail = listening_service.read_record(
            session, profile_id=profile.id, record_id=record_id
        )
        listening_asset_id = detail["domains"][0]["groups"][0]["asset_id"]
        assert listening_asset_id
        listening_assets.remove_group_photo(
            session,
            profile_id=profile.id,
            record_id=record_id,
            domain="health",
            group_id=group_id,
            request_id=str(uuid.uuid4()),
            expected_revision=detail["revision"],
        )
        listening_detail = listening_service.read_record(
            session, profile_id=profile.id, record_id=record_id
        )
        assert listening_detail["domains"][0]["groups"][0]["asset_id"] is None
        listening_relative_path = session.execute(
            text(
                "SELECT relative_path FROM local_listening_assets WHERE id=:id"
            ),
            {"id": listening_asset_id},
        ).scalar_one()
        return {
            "observation_id": observation_id,
            "observation_asset_id": observation_asset_id,
            "listening_record_id": record_id,
            "listening_asset_id": listening_asset_id,
            "listening_relative_path": str(listening_relative_path),
        }
    finally:
        session.close()


def _add_listening_record_with_photo(
    runtime: LocalRuntime,
    *,
    child_name: str,
    color: tuple[int, int, int],
) -> dict[str, str]:
    session = runtime.session()
    try:
        profile = session.scalars(select(LocalProfile)).one()
        term = session.execute(
            text("SELECT id FROM local_terms LIMIT 1")
        ).scalar_one()
        created = listening_service.create_record(
            session,
            profile_id=profile.id,
            request_id=str(uuid.uuid4()),
            term_id=term,
            child_name=child_name,
        )
        record_id = created["record_id"]
        detail = listening_service.read_record(
            session, profile_id=profile.id, record_id=record_id
        )
        group_id = detail["domains"][0]["groups"][0]["group_id"]
        imported = listening_assets.import_group_photo(
            session,
            runtime,
            profile_id=profile.id,
            record_id=record_id,
            domain="health",
            group_id=group_id,
            request_id=str(uuid.uuid4()),
            expected_revision=1,
            stream=io.BytesIO(_jpeg_bytes(color)),
            display_name="other-listening.jpg",
        )
        return {
            "record_id": record_id,
            "asset_id": imported["asset_id"],
            "group_id": group_id,
        }
    finally:
        session.close()


def _rewrite_listening_history_versions(
    db_path: Path,
    record_id: str,
    mutate,
) -> int:
    connection = sqlite3.connect(str(db_path))
    try:
        rows = connection.execute(
            "SELECT id, version, content_json "
            "FROM local_listening_record_versions "
            "WHERE record_id=? ORDER BY version",
            (record_id,),
        ).fetchall()
        changed = 0
        for row_id, version, raw in rows:
            content = json.loads(raw)
            if not mutate(content, int(version)):
                continue
            content_hash = hashlib.sha256(
                json.dumps(
                    content,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            ).hexdigest()
            connection.execute(
                "UPDATE local_listening_record_versions "
                "SET content_json=?, content_hash=? WHERE id=?",
                (
                    json.dumps(content, ensure_ascii=False),
                    content_hash,
                    row_id,
                ),
            )
            changed += 1
        connection.commit()
        return changed
    finally:
        connection.close()


def _asset_paths(db_path: Path, table: str, asset_id: str) -> list[str]:
    connection = sqlite3.connect(str(db_path))
    try:
        if table == "observation":
            rows = connection.execute(
                "SELECT relative_path FROM local_observation_assets WHERE id=? "
                "UNION ALL SELECT relative_path FROM "
                "local_observation_asset_derivatives WHERE asset_id=?",
                (asset_id, asset_id),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT relative_path FROM local_listening_assets WHERE id=?",
                (asset_id,),
            ).fetchall()
        return [str(row[0]) for row in rows]
    finally:
        connection.close()


def test_snapshot_freeze_identity_continuity_and_format_unchanged(tmp_path):
    source_root = tmp_path / "source"
    runtime = _runtime(source_root)
    try:
        profile_id = _initialize(runtime)
        _set_display(runtime, "冻结身份")
        state = _state(runtime.db_path)
        assert state["profile_id"] == profile_id
        assert state["change_seq"] == 1
        package = tmp_path / "freeze.kgmbackup"
        result = _snapshot(runtime, package)

        assert result.verified is True
        assert result.path == package
        assert result.size == package.stat().st_size
        assert result.sha256 == _sha256(package)
        assert set(result.manifest) == EXPECTED_MANIFEST_ROOT
        assert result.manifest["format_version"] == 1
        assert result.manifest["database_revision"] == head_revision()
        assert result.manifest["source_identity"] == SOURCE_IDENTITY
        assert result.continuity == SnapshotContinuity(
            state="archive",
            has_profile=True,
            profile_id=profile_id,
            lineage_id=state["lineage_id"],
            change_seq=1,
        )
        assert result.profile_id == profile_id
        assert result.lineage_id == state["lineage_id"]
        assert result.change_seq == 1
        assert result.has_profile is True
        assert result.source_identity == SOURCE_IDENTITY

        freeze = result.freeze_record()
        assert freeze.snapshot_id == result.snapshot_id
        assert freeze.size == result.size
        assert freeze.sha256 == result.sha256
        assert freeze.continuity == result.continuity
        assert freeze.source_identity == SOURCE_IDENTITY
        assert freeze.database_revision == head_revision()
        assert freeze.database_sha256 == result.manifest["database"]["sha256"]
        assert freeze.created_at == result.manifest["created_at"]

        verified = _snapshot_service(runtime).verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            assert verified.manifest == result.manifest
            assert verified.source_continuity == result.continuity
            assert verified.target_continuity == result.continuity
            assert verified.continuity == result.continuity
            assert verified.profile_id == profile_id
            assert verified.lineage_id == state["lineage_id"]
            assert verified.change_seq == 1
        finally:
            _snapshot_service(runtime).discard_verified(verified)
    finally:
        runtime.dispose()

    empty_root = tmp_path / "empty"
    empty = _runtime(empty_root)
    try:
        empty_package = tmp_path / "empty.kgmbackup"
        empty_result = _snapshot(empty, empty_package)
        assert empty_result.continuity == SnapshotContinuity(
            state="empty",
            has_profile=False,
            profile_id=None,
            lineage_id=None,
            change_seq=None,
        )
        assert empty_result.size == empty_package.stat().st_size
        assert empty_result.sha256 == _sha256(empty_package)
        assert set(empty_result.manifest) == EXPECTED_MANIFEST_ROOT
    finally:
        empty.dispose()


def test_snapshot_frozen_n7_releases_barrier_and_survives_local_write_to_n8(
    tmp_path,
):
    runtime = _runtime(tmp_path / "source")
    try:
        _initialize(runtime)
        for index in range(1, 8):
            _set_display(runtime, f"版本{index}")
        state = _state(runtime.db_path)
        assert state["change_seq"] == 7

        package = tmp_path / "n7.kgmbackup"
        result = _snapshot(runtime, package)
        assert result.change_seq == 7
        assert result.freeze_record().change_seq == 7

        # SnapshotService.create returned after releasing its exclusive lease.
        barrier = backup_barrier.get_barrier(runtime.data_dir)
        assert barrier.active_counts == (0, 0)
        assert barrier.intent_owner is None
        assert barrier.exclusive_owner is None

        # A real local save while the host uploads that frozen package is
        # allowed; it advances the live archive to N=8 only.
        _set_display(runtime, "版本8")
        assert _state(runtime.db_path)["change_seq"] == 8
        assert result.change_seq == 7
        assert result.freeze_record().change_seq == 7
        assert _display(runtime.db_path) == "版本8"

        # Verifying/identifying the frozen package still reads N=7 from its
        # own database copy, never backfilling from the active N=8 archive.
        verified = _snapshot_service(runtime).verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            assert verified.change_seq == 7
            assert verified.target_continuity == result.continuity
            assert verified.manifest["database"]["sha256"] == result.manifest[
                "database"
            ]["sha256"]
        finally:
            _snapshot_service(runtime).discard_verified(verified)
    finally:
        runtime.dispose()


def test_snapshot_current_and_history_resource_integrity(tmp_path):
    runtime = _runtime(tmp_path / "source")
    try:
        _initialize(runtime)
        ids = _make_observation_and_listening_history(runtime)
        connection = sqlite3.connect(str(runtime.db_path))
        try:
            observation_refs = connection.execute(
                "SELECT COUNT(*) FROM local_observation_version_photos "
                "WHERE asset_id=?",
                (ids["observation_asset_id"],),
            ).fetchone()[0]
            listening_refs = connection.execute(
                "SELECT COUNT(*) FROM local_listening_record_versions "
                "WHERE record_id=? AND content_json LIKE ?",
                (
                    ids["listening_record_id"],
                    f"%{ids['listening_asset_id']}%",
                ),
            ).fetchone()[0]
        finally:
            connection.close()
        assert observation_refs >= 1
        assert listening_refs >= 1

        package = tmp_path / "resources.kgmbackup"
        result = _snapshot(runtime, package)
        verified = _snapshot_service(runtime).verify(
            package, password=None, cancel=threading.Event()
        )
        try:
            manifest_paths = {
                item["path"] for item in verified.manifest["resources"]
            }
            observation_paths = _asset_paths(
                runtime.db_path, "observation", ids["observation_asset_id"]
            )
            listening_paths = _asset_paths(
                runtime.db_path, "listening", ids["listening_asset_id"]
            )
            assert len(observation_paths) >= 1
            assert len(listening_paths) == 1
            assert set(observation_paths) <= manifest_paths
            assert set(listening_paths) <= manifest_paths
        finally:
            _snapshot_service(runtime).discard_verified(verified)

        # Missing a historical listening original must refuse a new snapshot
        # without touching the already published package.
        listening_path = runtime.data_dir.joinpath(
            *ids["listening_relative_path"].split("/")
        )
        raw = listening_path.read_bytes()
        listening_path.unlink()
        rejected = tmp_path / "missing-history.kgmbackup"
        with pytest.raises(
            (backup_fs.BackupPathError, backup_format.BackupFormatError)
        ):
            _snapshot(runtime, rejected)
        assert not rejected.exists()
        listening_path.write_bytes(raw)

        # Replacing the historical file bytes with different bytes is also
        # detected by content integrity, not only by existence.
        listening_path.write_bytes(_jpeg_bytes((1, 2, 3)))
        corrupt = tmp_path / "corrupt-history.kgmbackup"
        with pytest.raises(backup_format.BackupFormatError) as raised:
            _snapshot(runtime, corrupt)
        assert raised.value.code == "BACKUP_RESOURCE_HASH"
        assert not corrupt.exists()
        listening_path.write_bytes(raw)

        # A historical listening JSON reference to a nonexistent asset is
        # rejected by strict database validation.
        tampered_db = tmp_path / "history-ref.db"
        src = sqlite3.connect(str(runtime.db_path))
        dst = sqlite3.connect(str(tampered_db))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        check = sqlite3.connect(str(tampered_db))
        try:
            row = check.execute(
                "SELECT id, content_json, content_hash "
                "FROM local_listening_record_versions "
                "WHERE record_id=? AND content_json LIKE ? LIMIT 1",
                (
                    ids["listening_record_id"],
                    f"%{ids['listening_asset_id']}%",
                ),
            ).fetchone()
            assert row is not None
            content = json.loads(row[1])
            for domain in content["domains"]:
                for group in domain["groups"]:
                    if group.get("asset_id") == ids["listening_asset_id"]:
                        group["asset_id"] = "f" * 32
            content_hash = hashlib.sha256(
                json.dumps(
                    content,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            ).hexdigest()
            check.execute(
                "UPDATE local_listening_record_versions "
                "SET content_json=?, content_hash=? WHERE id=?",
                (
                    json.dumps(content, ensure_ascii=False),
                    content_hash,
                    row[0],
                ),
            )
            check.commit()
        finally:
            check.close()
        with pytest.raises(backup_validate.BackupValidationError) as invalid:
            backup_validate.validate_database(
                tampered_db,
                migrate_old=False,
                require_current=True,
                scratch_dir=tmp_path / "schema" / "tampered",
            )
        assert invalid.value.code == "BACKUP_DB_LOGICAL_INVALID"
        assert result.path.is_file()
    finally:
        runtime.dispose()


def test_history_unused_rotation_key_validates_restores_and_rebacks_up(
    tmp_path,
):
    source_root = tmp_path / "source"
    source = _runtime(source_root)
    try:
        _initialize(source, display_name="历史旋转来源")
        ids = _make_observation_and_listening_history(source)
        record_id = ids["listening_record_id"]
        listening_asset_id = ids["listening_asset_id"]
    finally:
        source.dispose()

    # Equivalent legacy shape: a valid unused direction key remains in the
    # historical projection after its unreferenced asset row was removed.
    ghost_rotation_id = "r" * 22
    source_db = source_root / "data" / "kindergarten.db"

    def add_unused_rotation(content, version):
        if version < 2:
            return False
        content["rotations"][ghost_rotation_id] = 0
        return True

    changed = _rewrite_listening_history_versions(
        source_db, record_id, add_unused_rotation
    )
    assert changed >= 1
    connection = sqlite3.connect(str(source_db))
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM local_listening_assets WHERE id=?",
            (ghost_rotation_id,),
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM local_listening_assets WHERE id=?",
            (listening_asset_id,),
        ).fetchone()[0] == 1
        for version, raw in connection.execute(
            "SELECT version, content_json "
            "FROM local_listening_record_versions "
            "WHERE record_id=? ORDER BY version",
            (record_id,),
        ):
            content = json.loads(raw)
            if version >= 2:
                assert ghost_rotation_id in content["rotations"]
            else:
                assert ghost_rotation_id not in content["rotations"]
            for domain in content["domains"]:
                for group in domain["groups"]:
                    assert group.get("asset_id") != ghost_rotation_id
    finally:
        connection.close()

    source = _runtime(source_root)
    try:
        package = tmp_path / "unused-rotation.kgmbackup"
        result = _snapshot(source, package)
        service = _snapshot_service(source)
        verified = service.verify(
            package, password=None, cancel=threading.Event()
        )
        staging_root = verified.staging_root
        try:
            assert verified.target_continuity == result.continuity
        finally:
            service.discard_verified(verified)
        assert not staging_root.exists()
        source_state = _state(source.db_path)
    finally:
        source.dispose()

    target = _runtime(tmp_path / "target")
    try:
        _initialize(target, display_name="历史旋转目标")
        ledger = _FakeLedger()
        core = RestoreCore(
            target,
            app_version=APP_VERSION,
            source_identity=SOURCE_IDENTITY,
            continuity_sink=ledger,
        )
        op, _preview, prepared = _preview_prepare(core, package)
        installed = core.install(
            prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        assert installed.state == "installed_retired"
        assert core.reopen().state == "reopened"
        assert core.confirm_host_rebuilt(op).state == "committed"
        assert _state(target.db_path) == source_state

        connection = sqlite3.connect(str(target.db_path))
        try:
            restored = connection.execute(
                "SELECT version, content_json "
                "FROM local_listening_record_versions "
                "WHERE record_id=? ORDER BY version",
                (record_id,),
            ).fetchall()
            assert len(restored) >= 2
            assert all(
                (
                    json.loads(raw)["rotations"][ghost_rotation_id] == 0
                    if version >= 2
                    else ghost_rotation_id not in json.loads(raw)["rotations"]
                )
                for version, raw in restored
            )
            ghost_versions = sum(
                1
                for version, _raw in restored
                if version >= 2
            )
            assert connection.execute(
                "SELECT COUNT(*) FROM local_listening_assets WHERE id=?",
                (ghost_rotation_id,),
            ).fetchone()[0] == 0
            assert connection.execute(
                "SELECT COUNT(*) FROM local_listening_assets WHERE id=?",
                (listening_asset_id,),
            ).fetchone()[0] == 1
        finally:
            connection.close()

        # Reopening the restored archive and creating a fresh backup must
        # keep accepting the same historical projection and assets.
        rebackup = tmp_path / "reopened-rebackup.kgmbackup"
        rebound = _snapshot(target, rebackup)
        assert rebound.verified
        service = _snapshot_service(target)
        rebound_verified = service.verify(
            rebackup, password=None, cancel=threading.Event()
        )
        try:
            assert rebound_verified.target_continuity == rebound.continuity
            check = sqlite3.connect(str(rebound_verified.database_path))
            try:
                assert check.execute(
                    "SELECT COUNT(*) FROM local_listening_record_versions "
                    "WHERE record_id=? AND content_json LIKE ?",
                    (record_id, f"%{ghost_rotation_id}%"),
                ).fetchone()[0] == ghost_versions
            finally:
                check.close()
        finally:
            service.discard_verified(rebound_verified)
    finally:
        target.dispose()


def test_history_rotation_structure_cross_record_and_missing_group_refs(
    tmp_path,
):
    runtime = _runtime(tmp_path / "source")
    try:
        _initialize(runtime, display_name="历史旋转边界")
        ids = _make_observation_and_listening_history(runtime)
        record_id = ids["listening_record_id"]
        other = _add_listening_record_with_photo(
            runtime,
            child_name="另一记录幼儿",
            color=(25, 65, 105),
        )
        other_asset_id = other["asset_id"]
        base_db = tmp_path / "base.db"
        source_connection = sqlite3.connect(str(runtime.db_path))
        target_connection = sqlite3.connect(str(base_db))
        try:
            source_connection.backup(target_connection)
        finally:
            target_connection.close()
            source_connection.close()
    finally:
        runtime.dispose()

    ghost_rotation_id = "u" * 22
    allowed_db = tmp_path / "allowed.db"
    shutil.copy2(base_db, allowed_db)
    assert _rewrite_listening_history_versions(
        allowed_db,
        record_id,
        lambda content, version: (
            version >= 2
            and content["rotations"].__setitem__(ghost_rotation_id, 0) is None
        ),
    ) >= 1

    def validate(db_path: Path, name: str):
        scratch = tmp_path / "schema" / name
        scratch.mkdir(parents=True, exist_ok=True)
        return backup_validate.validate_database(
            db_path,
            migrate_old=False,
            require_current=True,
            scratch_dir=scratch,
        )

    assert validate(allowed_db, "allowed")["revision"] == NEW_HEAD

    # A valid unused key may retain any legal rotation value; only its
    # structure/value and ownership are constrained once unreferenced.
    nonzero_db = tmp_path / "allowed-nonzero.db"
    shutil.copy2(allowed_db, nonzero_db)
    assert _rewrite_listening_history_versions(
        nonzero_db,
        record_id,
        lambda content, version: (
            version == 2
            and content["rotations"].__setitem__(ghost_rotation_id, 3) is None
        ),
    ) == 1
    assert validate(nonzero_db, "allowed-nonzero")["revision"] == NEW_HEAD

    missing_group_db = tmp_path / "missing-group.db"
    shutil.copy2(allowed_db, missing_group_db)

    def replace_group_reference(content, version):
        if version < 2:
            return False
        changed = False
        for domain in content["domains"]:
            for group in domain["groups"]:
                if group.get("asset_id") is not None:
                    group["asset_id"] = "m" * 22
                    changed = True
        return changed

    assert _rewrite_listening_history_versions(
        missing_group_db, record_id, replace_group_reference
    ) >= 1
    with pytest.raises(backup_validate.BackupValidationError) as missing:
        validate(missing_group_db, "missing-group")
    assert missing.value.code == "BACKUP_DB_LOGICAL_INVALID"
    assert missing.value.message == "备份数据库倾听历史照片引用缺失"

    cross_record_db = tmp_path / "cross-record.db"
    shutil.copy2(allowed_db, cross_record_db)
    assert _rewrite_listening_history_versions(
        cross_record_db,
        record_id,
        lambda content, version: (
            version == 2
            and content["rotations"].__setitem__(other_asset_id, 0) is None
        ),
    ) == 1
    with pytest.raises(backup_validate.BackupValidationError) as cross:
        validate(cross_record_db, "cross-record")
    assert cross.value.code == "BACKUP_DB_LOGICAL_INVALID"
    assert cross.value.message == "备份数据库倾听历史旋转引用不合法"

    for label, bad_value in (
        ("quarter-range", 4),
        ("quarter-type", "0"),
        ("quarter-bool", True),
    ):
        bad_value_db = tmp_path / f"{label}.db"
        shutil.copy2(allowed_db, bad_value_db)
        assert _rewrite_listening_history_versions(
            bad_value_db,
            record_id,
            lambda content, version, value=bad_value: (
                version == 2
                and content["rotations"].__setitem__(
                    ghost_rotation_id, value
                ) is None
            ),
        ) == 1
        with pytest.raises(backup_validate.BackupValidationError) as invalid:
            validate(bad_value_db, label)
        assert invalid.value.code == "BACKUP_DB_LOGICAL_INVALID"
        assert invalid.value.message == "备份数据库倾听历史旋转引用不合法"

    bad_key_db = tmp_path / "bad-key.db"
    shutil.copy2(allowed_db, bad_key_db)
    assert _rewrite_listening_history_versions(
        bad_key_db,
        record_id,
        lambda content, version: (
            version == 2
            and content["rotations"].__setitem__("bad key!", 0) is None
        ),
    ) == 1
    with pytest.raises(backup_validate.BackupValidationError) as bad_key:
        validate(bad_key_db, "bad-key")
    assert bad_key.value.code == "BACKUP_DB_LOGICAL_INVALID"
    assert bad_key.value.message == "备份数据库倾听历史旋转引用不合法"


def test_restore_phases_commit_only_after_core_reopen_and_host_rebuild(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    target = _runtime(tmp_path / "target")
    try:
        _initialize(source, display_name="来源档案")
        _set_display(source, "来源档案二")
        expected = _state(source.db_path)
        package = tmp_path / "source.kgmbackup"
        result = _snapshot(source, package)

        _initialize(target, display_name="目标旧档")
        old_state = _state(target.db_path)
        old_display = _display(target.db_path)
        ledger = _FakeLedger()
        core = RestoreCore(
            target,
            app_version=APP_VERSION,
            source_identity=SOURCE_IDENTITY,
            continuity_sink=ledger,
        )
        assert isinstance(core.continuity_sink, ContinuitySwitchSink)
        operation_id, preview, prepared = _preview_prepare(core, package)
        assert preview.package_sha256 == result.sha256
        assert preview.package_bytes == result.size
        assert ledger.events == []

        installed = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        assert installed.state == "installed_retired"
        assert installed.reopen_required is True
        assert "continuity_state_pending" not in installed.warnings
        assert ledger.names() == ["pending", "installed"]
        assert ledger.generation == 1
        assert ledger.pending is True
        assert ledger.adopted is None
        assert ledger.coverage is None
        assert target.prepared is False  # engine closed is not success

        transition = core.continuity_transition(operation_id)
        assert transition is not None
        assert transition.snapshot_id == result.snapshot_id
        assert transition.package_sha256 == result.sha256
        assert transition.package_bytes == result.size
        assert transition.source_revision == head_revision()
        assert transition.target_revision == head_revision()
        assert transition.source_continuity == result.continuity
        assert transition.target_continuity == result.continuity
        assert transition.old_continuity == SnapshotContinuity(
            state="archive",
            has_profile=True,
            profile_id=old_state["profile_id"],
            lineage_id=old_state["lineage_id"],
            change_seq=old_state["change_seq"],
        )
        assert transition.source_identity == SOURCE_IDENTITY
        assert transition.source_continuity.change_seq == expected["change_seq"] == 1

        premature = core.confirm_host_rebuilt(operation_id)
        assert premature.state == "stale"
        assert ledger.names() == ["pending", "installed"]
        assert ledger.generation == 1

        reopened = core.reopen()
        assert reopened.state == "reopened"
        assert "continuity_state_pending" not in (reopened.notice or {})
        assert ledger.names() == ["pending", "installed", "reopened"]
        assert ledger.generation == 1  # core reopen alone does not switch G
        assert ledger.pending is True
        assert ledger.adopted is None
        assert target.prepared is True
        assert _state(target.db_path)["lineage_id"] == expected["lineage_id"]
        assert _state(target.db_path)["change_seq"] == expected["change_seq"]
        assert _display(target.db_path) == "来源档案二"

        committed = core.confirm_host_rebuilt(operation_id)
        assert committed.state == "committed"
        assert ledger.names() == [
            "pending",
            "installed",
            "reopened",
            "committed",
        ]
        assert ledger.generation == 2
        assert ledger.pending is False
        assert ledger.adopted == transition
        assert ledger.coverage is None
        assert ledger.upload_success_time is None
        assert core.continuity_phase(operation_id) == "committed"

        # Replayed callback is idempotent and adds no second generation.
        replay = core.confirm_host_rebuilt(operation_id)
        assert replay.state == "committed"
        assert ledger.names() == [
            "pending",
            "installed",
            "reopened",
            "committed",
        ]
        assert ledger.generation == 2
    finally:
        target.dispose()
        source.dispose()


def test_commit_ledger_failure_after_reopen_keeps_restored_data_pending_and_retryable(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    target = _runtime(tmp_path / "target")
    try:
        _initialize(source, display_name="账本失败来源")
        _set_display(source, "账本失败来源二")
        package = tmp_path / "source.kgmbackup"
        snapshot = _snapshot(source, package)
        _initialize(target, display_name="账本失败目标")
        ledger = _FakeLedger()
        ledger.fail["restore_committed"] = 1
        core = RestoreCore(
            target,
            app_version=APP_VERSION,
            continuity_sink=ledger,
        )
        op, _preview, prepared = _preview_prepare(core, package)
        installed = core.install(
            prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        assert installed.state == "installed_retired"
        assert core.reopen().state == "reopened"
        failed = core.confirm_host_rebuilt(op)
        assert failed.state == "pending"
        assert failed.error_code == "RESTORE_CONTINUITY_COMMIT_FAILED"
        assert ledger.names() == ["pending", "installed", "reopened", "committed"]
        assert ledger.pending is True
        assert ledger.generation == 1
        assert ledger.adopted is None
        assert ledger.coverage is None
        assert target.prepared is True
        assert _state(target.db_path)["lineage_id"] == snapshot.lineage_id
        assert _state(target.db_path)["change_seq"] == snapshot.change_seq
        assert core.continuity_error(op) == "TEST_LEDGER_FAILURE"

        retried = core.confirm_host_rebuilt(op)
        assert retried.state == "committed"
        assert ledger.generation == 2
        assert ledger.pending is False
        assert ledger.adopted == core.continuity_transition(op)
        assert ledger.coverage is None
        assert ledger.upload_success_time is None
    finally:
        target.dispose()
        source.dispose()


def test_restore_pending_failure_and_cancel_keep_old_archive_and_coverage(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    package = tmp_path / "source.kgmbackup"
    try:
        _initialize(source, display_name="来源")
        _set_display(source, "来源二")
        _snapshot(source, package)
    finally:
        source.dispose()

    # Pending ledger persistence failure aborts before any live switch.
    target1 = _runtime(tmp_path / "target1")
    try:
        _initialize(target1, display_name="旧档一")
        old1 = _state(target1.db_path)
        old_display1 = _display(target1.db_path)
        ledger1 = _FakeLedger()
        ledger1.coverage = {"lineage_id": old1["lineage_id"], "k": 0}
        ledger1.fail["restore_pending"] = 1
        core1 = RestoreCore(
            target1,
            app_version=APP_VERSION,
            continuity_sink=ledger1,
        )
        op1, _preview1, prepared1 = _preview_prepare(core1, package)
        failed = core1.install(
            prepared1, hooks=_Hooks(), cancel=threading.Event()
        )
        assert failed.state == "failed_keep_old"
        assert failed.warnings == ("RESTORE_CONTINUITY_PENDING_FAILED",)
        assert target1.prepared is True
        assert _state(target1.db_path) == old1
        assert _display(target1.db_path) == old_display1
        assert ledger1.events[0][0] == "pending"
        assert ledger1.pending is False
        assert ledger1.generation == 1
        assert ledger1.coverage == {
            "lineage_id": old1["lineage_id"],
            "k": 0,
        }
        assert ledger1.adopted is None
        assert core1.continuity_phase(op1) != "committed"
    finally:
        target1.dispose()

    # Cancel after pending but before the first rename restores old facts.
    target2 = _runtime(tmp_path / "target2")
    try:
        _initialize(target2, display_name="旧档二")
        old2 = _state(target2.db_path)
        old_display2 = _display(target2.db_path)
        ledger2 = _FakeLedger()
        ledger2.coverage = {"lineage_id": old2["lineage_id"], "k": 0}
        cancel = threading.Event()
        core2 = RestoreCore(
            target2,
            app_version=APP_VERSION,
            continuity_sink=ledger2,
        )
        op2, _preview2, prepared2 = _preview_prepare(core2, package)
        canceled = core2.install(
            prepared2,
            hooks=_CancelAfterIdleHooks(),
            cancel=cancel,
        )
        assert canceled.state == "canceled"
        assert ledger2.names() == ["pending", "failed"]
        assert ledger2.events[-1][2] == "canceled"
        assert ledger2.pending is False
        assert ledger2.generation == 1
        assert ledger2.adopted is None
        assert ledger2.coverage == {
            "lineage_id": old2["lineage_id"],
            "k": 0,
        }
        assert target2.prepared is True
        assert _state(target2.db_path) == old2
        assert _display(target2.db_path) == old_display2
        assert core2.continuity_phase(op2) == "failed:canceled"
    finally:
        target2.dispose()


def test_restore_failure_after_live_move_rolls_back_and_reconciles_ledger(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    target = _runtime(tmp_path / "target")
    try:
        _initialize(source, display_name="来源失败")
        package = tmp_path / "source.kgmbackup"
        _snapshot(source, package)

        _initialize(target, display_name="旧档回滚")
        _set_display(target, "旧档回滚二")
        old_state = _state(target.db_path)
        old_display = _display(target.db_path)
        ledger = _FakeLedger()
        ledger.coverage = {"lineage_id": old_state["lineage_id"], "k": 1}

        def fault(stage: str) -> None:
            if stage == "after_old_db_main":
                raise RuntimeError("injected after old db rename")

        core = RestoreCore(
            target,
            app_version=APP_VERSION,
            continuity_sink=ledger,
            fault_injector=fault,
        )
        op, _preview, prepared = _preview_prepare(core, package)
        result = core.install(
            prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        assert result.state == "failed_keep_old"
        assert result.reopen_required is False
        assert ledger.names() == ["pending", "failed"]
        assert ledger.events[-1][2] == "rolled_back"
        assert ledger.pending is False
        assert ledger.generation == 1
        assert ledger.adopted is None
        assert ledger.coverage == {
            "lineage_id": old_state["lineage_id"],
            "k": 1,
        }
        assert target.prepared is True
        assert _state(target.db_path) == old_state
        assert _display(target.db_path) == old_display
        assert core.continuity_phase(op) == "failed:rolled_back"
    finally:
        target.dispose()
        source.dispose()


def test_old_0030_archive_upgrade_and_old_copy_continuity_determination(
    tmp_path,
):
    data_dir = tmp_path / "old" / "data"
    data_dir.mkdir(parents=True)
    db_path = data_dir / "kindergarten.db"
    alembic_command.upgrade(alembic_config(db_path), OLD_HEAD)
    engine = create_local_engine(db_path)
    try:
        factory = sessionmaker(
            bind=engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
        session = factory()
        try:
            profile_service.initialize(
                session,
                normalize_initialization(
                    request_id="99999999-9999-4999-8999-999999999999",
                    display_name="旧档 0030",
                    class_name="中一班",
                    grade="middle",
                    term_name="秋季学期",
                    start_date="2026-09-07",
                    end_date="2026-10-30",
                    school_name="WD1 合成幼儿园",
                ),
                as_of_date=date(2026, 9, 8),
            )
            session.commit()
        finally:
            session.close()
    finally:
        engine.dispose()

    # A copy of the old 0030 source validates strictly: source has no F/N,
    # while its migrated target copy gets a new local lineage at N=0.
    old_copy = tmp_path / "old-copy.db"
    shutil.copy2(db_path, old_copy)
    old_schema_dir = tmp_path / "old-schema"
    old_schema_dir.mkdir()
    facts = backup_validate.validate_database(
        old_copy,
        migrate_old=True,
        require_current=False,
        scratch_dir=old_schema_dir,
    )
    assert facts["source_revision"] == OLD_HEAD
    assert facts["revision"] == NEW_HEAD
    assert facts["source_continuity"]["state"] == "legacy_archive"
    assert facts["source_continuity"]["has_profile"] is True
    assert facts["source_continuity"]["lineage_id"] is None
    assert facts["source_continuity"]["change_seq"] is None
    assert facts["target_continuity"]["state"] == "archive"
    assert len(facts["target_continuity"]["lineage_id"]) >= 16
    assert facts["target_continuity"]["change_seq"] == 0

    # The original old archive is untouched and upgrades on first open.
    check = sqlite3.connect(str(db_path))
    try:
        tables = {
            row[0]
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "local_continuity_state" not in tables
    finally:
        check.close()

    runtime = LocalRuntime(data_dir, credential_root=tmp_path / "old" / "cred")
    try:
        runtime.prepare()
        assert runtime.current_revision == NEW_HEAD
        state = _state(runtime.db_path)
        assert state["change_seq"] == 0
        assert 16 <= len(state["lineage_id"]) <= 64
        package = tmp_path / "old-upgraded.kgmbackup"
        result = _snapshot(runtime, package)
        assert result.continuity.state == "archive"
        assert result.lineage_id == state["lineage_id"]
        assert result.change_seq == 0
        assert result.profile_id == state["profile_id"]

        target = _runtime(tmp_path / "target")
        try:
            ledger = _FakeLedger()
            core = RestoreCore(
                target,
                app_version=APP_VERSION,
                continuity_sink=ledger,
            )
            op, _preview, prepared = _preview_prepare(core, package)
            installed = core.install(
                prepared, hooks=_Hooks(), cancel=threading.Event()
            )
            assert installed.state == "installed_retired"
            assert core.reopen().state == "reopened"
            assert core.confirm_host_rebuilt(op).state == "committed"
            transition = core.continuity_transition(op)
            assert transition.source_continuity == result.continuity
            assert transition.target_continuity == result.continuity
            assert transition.old_continuity.state == "empty"
            assert _state(target.db_path)["lineage_id"] == state["lineage_id"]
            assert ledger.generation == 2
            assert ledger.coverage is None
        finally:
            target.dispose()
    finally:
        runtime.dispose()


def test_same_f_n_fork_old_point_different_archive_and_normal_restart(
    tmp_path,
):
    source_root = tmp_path / "source"
    source = _runtime(source_root)
    try:
        _initialize(source, display_name="分支源")
        _set_display(source, "分支源一")
        p1 = tmp_path / "n1.kgmbackup"
        r1 = _snapshot(source, p1)
        _set_display(source, "分支源二")
        p2 = tmp_path / "n2.kgmbackup"
        r2 = _snapshot(source, p2)
        assert r1.continuity.lineage_id == r2.continuity.lineage_id
        assert (r1.change_seq, r2.change_seq) == (1, 2)
    finally:
        source.dispose()

    # Copy the archive at F/N=2 and change business content without bumping
    # N to simulate a same-F same-N fork.
    fork_root = tmp_path / "fork"
    fork_root.mkdir()
    shutil.copytree(source_root / "data", fork_root / "data")
    fork_connection = sqlite3.connect(str(fork_root / "data" / "kindergarten.db"))
    try:
        fork_connection.execute(
            "UPDATE local_profile SET display_name='同F同号分叉' "
            "WHERE singleton=1"
        )
        fork_connection.commit()
    finally:
        fork_connection.close()
    fork = _runtime(fork_root)
    try:
        p_fork = tmp_path / "fork.kgmbackup"
        r_fork = _snapshot(fork, p_fork)
        assert r_fork.continuity == r2.continuity
        assert r_fork.snapshot_id != r2.snapshot_id
        assert r_fork.sha256 != r2.sha256
        assert r_fork.manifest["database"]["sha256"] != r2.manifest[
            "database"
        ]["sha256"]
    finally:
        fork.dispose()

    other_source = _runtime(tmp_path / "other-source")
    try:
        _initialize(
            other_source,
            request_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            display_name="异档",
        )
        p_other = tmp_path / "other.kgmbackup"
        r_other = _snapshot(other_source, p_other)
        assert r_other.continuity.lineage_id != r2.continuity.lineage_id
        assert r_other.change_seq == 0
    finally:
        other_source.dispose()

    target = _runtime(tmp_path / "target")
    try:
        _initialize(target, display_name="目标旧档")
        ledger = _FakeLedger()

        def restore_once(package: Path):
            core = RestoreCore(
                target,
                app_version=APP_VERSION,
                source_identity=SOURCE_IDENTITY,
                continuity_sink=ledger,
            )
            op, _preview, prepared = _preview_prepare(core, package)
            installed = core.install(
                prepared, hooks=_Hooks(), cancel=threading.Event()
            )
            assert installed.state == "installed_retired"
            assert core.reopen().state == "reopened"
            commit = core.confirm_host_rebuilt(op)
            assert commit.state == "committed"
            return core, op, core.continuity_transition(op)

        _core2, _op2, t2 = restore_once(p2)
        assert ledger.generation == 2
        assert t2.target_continuity == r2.continuity
        assert ledger.adopted == t2
        assert ledger.coverage is None

        # Older point with the same F/N direction and lower N is a new
        # restore generation; it never inherits or invents coverage K.
        _core1, _op1, t1 = restore_once(p1)
        assert ledger.generation == 3
        assert t1.old_continuity == r2.continuity
        assert t1.target_continuity == r1.continuity
        assert (t1.target_continuity.lineage_id, t1.target_continuity.change_seq) == (
            r1.continuity.lineage_id,
            1,
        )
        assert ledger.adopted == t1
        assert ledger.coverage is None

        # Same F and same N but different verified package bytes is still a
        # distinct transition identity; F/N alone never proves coverage.
        _corefork, _opfork, tfork = restore_once(p_fork)
        assert ledger.generation == 4
        assert tfork.target_continuity == t2.target_continuity
        assert tfork.snapshot_id != t2.snapshot_id
        assert tfork.package_sha256 != t2.package_sha256
        assert ledger.adopted == tfork
        assert ledger.coverage is None

        # A different archive F is isolated as another generation.
        _coreother, op_other, tother = restore_once(p_other)
        assert ledger.generation == 5
        assert tother.old_continuity.lineage_id != tother.target_continuity.lineage_id
        assert tother.target_continuity == r_other.continuity
        assert ledger.adopted == tother
        assert ledger.coverage is None

        events_before_restart = len(ledger.events)
        target.dispose()
        reopened = LocalRuntime(
            target.data_dir, credential_root=target.credential_root
        )
        try:
            reopened.prepare()
            assert reopened.restore_notice is None
            assert reopened.restore_continuity is None
            assert _state(reopened.db_path)["lineage_id"] == r_other.continuity.lineage_id
            assert _state(reopened.db_path)["change_seq"] == 0
            fresh_core = RestoreCore(
                reopened,
                app_version=APP_VERSION,
                continuity_sink=ledger,
            )
            assert fresh_core.startup_continuity_transition() is None
            stale = fresh_core.confirm_host_rebuilt(op_other)
            assert stale.state == "stale"
            assert len(ledger.events) == events_before_restart
            assert ledger.generation == 5
        finally:
            reopened.dispose()
    finally:
        # target may already be disposed; dispose is idempotent.
        target.dispose()


def test_reset_creates_new_lineage_and_snapshot_does_not_reinherit_old_state(
    tmp_path,
):
    runtime = _runtime(tmp_path / "reset")
    try:
        profile_id = _initialize(runtime, display_name="重置前")
        _set_display(runtime, "重置前二")
        before = _state(runtime.db_path)
        session = runtime.session()
        try:
            summary = reset_service.reset_teacher_data(
                session,
                profile_id=profile_id,
                data_dir=runtime.data_dir,
            )
            assert summary["cleared"].get("local_continuity_state") == 1
        finally:
            session.close()
        new_profile_id = _initialize(
            runtime,
            request_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            display_name="重置后",
        )
        after = _state(runtime.db_path)
        assert after["profile_id"] == new_profile_id
        assert after["lineage_id"] != before["lineage_id"]
        assert after["change_seq"] == 0
        package = tmp_path / "reset.kgmbackup"
        result = _snapshot(runtime, package)
        assert result.continuity.lineage_id == after["lineage_id"]
        assert result.continuity.lineage_id != before["lineage_id"]
        assert result.change_seq == 0
    finally:
        runtime.dispose()


def test_crash_after_installed_reopen_recovers_target_and_pending_metadata(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    package = tmp_path / "source.kgmbackup"
    try:
        _initialize(source, display_name="崩溃来源")
        _set_display(source, "崩溃来源二")
        expected = _state(source.db_path)
        result = _snapshot(source, package)
    finally:
        source.dispose()

    target = _runtime(tmp_path / "target")
    try:
        _initialize(target, display_name="崩溃前旧档")
        old_state = _state(target.db_path)
        ledger = _FakeLedger()

        def crash(stage: str) -> None:
            if stage == "after_installed_journal":
                raise _Crash(stage)

        core = RestoreCore(
            target,
            app_version=APP_VERSION,
            source_identity=SOURCE_IDENTITY,
            continuity_sink=ledger,
            fault_injector=crash,
        )
        op, _preview, prepared = _preview_prepare(core, package)
        with pytest.raises(_Crash):
            core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
        transition = core.continuity_transition(op)
        assert transition is not None
        assert ledger.names() == ["pending"]
        assert ledger.pending is True
        assert ledger.generation == 1
        assert ledger.adopted is None
        assert target.prepared is False
        target.dispose()

        reopened = LocalRuntime(
            target.data_dir, credential_root=target.credential_root
        )
        try:
            reopened.prepare()
            assert reopened.restore_notice is not None
            assert reopened.restore_notice["state"] == "installed"
            assert reopened.restore_continuity is not None
            recovered_transition = RestoreContinuityTransition.from_dict(
                reopened.restore_continuity
            )
            assert recovered_transition == transition
            assert _state(reopened.db_path)["lineage_id"] == expected["lineage_id"]
            assert _state(reopened.db_path)["change_seq"] == expected["change_seq"]
            paths = __import__(
                "app.local.restore_fs", fromlist=["operation_paths"]
            ).operation_paths(reopened, op, create=False)
            assert paths.old_dir.joinpath("db", "kindergarten.db").is_file()
            assert paths.protection_path.is_file()
            assert paths.journal_path.exists() is False
            new_core = RestoreCore(
                reopened,
                app_version=APP_VERSION,
                continuity_sink=ledger,
            )
            assert new_core.startup_continuity_transition() == transition
            # The restarted process has not rebuilt the host yet; old G is
            # not replaced and no commit happens merely because files exist.
            assert new_core.confirm_host_rebuilt(op).state == "stale"
            assert new_core.confirm_recovered_host_rebuilt("f" * 32).state == "stale"
            assert ledger.names() == ["pending"]
            assert ledger.generation == 1
            assert ledger.pending is True
            assert _state(reopened.db_path)["lineage_id"] != old_state["lineage_id"]
            assert result.snapshot_id == transition.snapshot_id

            # Only after the host rebuild succeeds may the recovered target
            # commit its new generation; coverage is still not invented.
            recovered = new_core.confirm_recovered_host_rebuilt(op)
            assert recovered.state == "committed"
            assert ledger.names() == ["pending", "committed"]
            assert ledger.generation == 2
            assert ledger.pending is False
            assert ledger.adopted == transition
            assert ledger.coverage is None
            assert new_core.confirm_recovered_host_rebuilt(op).state == "committed"
            assert len(ledger.events) == 2
        finally:
            reopened.dispose()
    finally:
        target.dispose()


def test_stale_restore_callback_cannot_commit_after_new_preview(tmp_path):
    source = _runtime(tmp_path / "source")
    target = _runtime(tmp_path / "target")
    try:
        _initialize(source, display_name="失效回调来源")
        package = tmp_path / "source.kgmbackup"
        _snapshot(source, package)
        _initialize(target, display_name="失效回调目标")
        ledger = _FakeLedger()
        core = RestoreCore(
            target,
            app_version=APP_VERSION,
            continuity_sink=ledger,
        )
        op1, _preview1, prepared1 = _preview_prepare(core, package)
        installed = core.install(
            prepared1, hooks=_Hooks(), cancel=threading.Event()
        )
        assert installed.state == "installed_retired"
        assert core.reopen().state == "reopened"
        assert ledger.names() == ["pending", "installed", "reopened"]

        # A newer preview supersedes the old reopened callback.
        other = uuid.uuid4().hex
        core.preview(
            package,
            None,
            operation_id=other,
            cancel=threading.Event(),
        )
        stale = core.confirm_host_rebuilt(op1)
        assert stale.state == "stale"
        assert stale.error_code == "RESTORE_NOT_REOPENED"
        assert ledger.names() == ["pending", "installed", "reopened"]
        assert ledger.generation == 1
        assert ledger.pending is True
        assert ledger.adopted is None
        assert core.confirm_host_rebuilt("f" * 32).state == "stale"
    finally:
        target.dispose()
        source.dispose()


def test_seeded_restore_preserves_history_resources_and_unknown_task_without_dispatch(
    tmp_path, monkeypatch
):
    _install_memory_dpapi(monkeypatch)
    source = _runtime(tmp_path / "source")
    target = _runtime(tmp_path / "target")
    try:
        evidence = seed_existing_runtime(source)
        validate_fixture(source, evidence)
        package = tmp_path / "seeded.kgmbackup"
        result = _snapshot(source, package)
        source_state = _state(source.db_path)
        assert result.continuity.state == "archive"
        assert result.lineage_id == source_state["lineage_id"]
        assert result.change_seq == source_state["change_seq"]
        assert result.change_seq > 0

        def task_summary(db_path: Path) -> dict:
            connection = sqlite3.connect(str(db_path))
            try:
                statuses = dict(
                    connection.execute(
                        "SELECT status, COUNT(*) FROM local_ai_tasks GROUP BY status"
                    ).fetchall()
                )
                tasks = connection.execute(
                    "SELECT id, status, current_execution_id, generation "
                    "FROM local_ai_tasks WHERE status='outcome_unknown'"
                ).fetchall()
                attempts = connection.execute(
                    "SELECT COUNT(*) FROM local_ai_attempts"
                ).fetchone()[0]
                executions = connection.execute(
                    "SELECT COUNT(*) FROM local_ai_executions"
                ).fetchone()[0]
                return {
                    "statuses": statuses,
                    "unknown_tasks": tasks,
                    "attempts": attempts,
                    "executions": executions,
                }
            finally:
                connection.close()

        before_tasks = task_summary(source.db_path)
        assert before_tasks["statuses"].get("outcome_unknown", 0) >= 1
        assert before_tasks["unknown_tasks"]

        ledger = _FakeLedger()
        core = RestoreCore(
            target,
            app_version=APP_VERSION,
            source_identity=SOURCE_IDENTITY,
            continuity_sink=ledger,
        )
        op, preview, prepared = _preview_prepare(core, package)
        assert preview.source_revision == head_revision()
        installed = core.install(
            prepared, hooks=_Hooks(), cancel=threading.Event()
        )
        assert installed.state == "installed_retired"
        assert core.reopen().state == "reopened"
        assert core.confirm_host_rebuilt(op).state == "committed"
        assert ledger.generation == 2
        assert ledger.coverage is None

        assert _state(target.db_path)["lineage_id"] == source_state["lineage_id"]
        assert _state(target.db_path)["change_seq"] == source_state["change_seq"]
        after_tasks = task_summary(target.db_path)
        assert after_tasks == before_tasks

        # Historical observation resources referenced only by retained
        # history exist in the restored target with matching bytes.
        connection = sqlite3.connect(str(target.db_path))
        try:
            historical = connection.execute(
                "SELECT a.relative_path, a.content_hash "
                "FROM local_observation_assets a "
                "JOIN local_observation_version_photos p ON p.asset_id=a.id "
                "WHERE a.observation_id != ("
                "  SELECT observation_id FROM local_observation_draft_photos "
                "  LIMIT 1"
                ") LIMIT 1"
            ).fetchone()
        finally:
            connection.close()
        if historical is not None:
            rel, digest = historical
            target_file = target.data_dir.joinpath(*rel.split("/"))
            assert target_file.is_file()
            assert hashlib.sha256(target_file.read_bytes()).hexdigest() == digest

        # Cold-start AI recovery must not dispatch the retained unknown task.
        session = target.session()
        try:
            before_recover = task_summary(target.db_path)
            ai_task_service.recover_on_start(
                session, now=utc_now()
            )
            after_recover = task_summary(target.db_path)
            assert after_recover == before_recover
            assert after_recover["unknown_tasks"] == before_tasks["unknown_tasks"]
        finally:
            session.close()
    finally:
        target.dispose()
        source.dispose()


def test_continuity_transition_validation_and_sink_contract(tmp_path):
    lineage = "0123456789abcdef0123456789abcdef"
    point = SnapshotContinuity(
        state="archive",
        has_profile=True,
        profile_id="p" * 32,
        lineage_id=lineage,
        change_seq=3,
    )
    transition = RestoreContinuityTransition(
        operation_id="1" * 32,
        snapshot_id="2" * 32,
        package_sha256="a" * 64,
        package_bytes=123,
        source_revision=NEW_HEAD,
        target_revision=NEW_HEAD,
        source_continuity=point,
        old_continuity=point,
        target_continuity=point,
        source_identity={"fixture": "wd1"},
    )
    raw = transition.as_dict()
    assert "path" not in raw
    assert RestoreContinuityTransition.from_dict(raw) == transition
    for key, bad in (
        ("operation_id", "../" + "1" * 29),
        ("snapshot_id", "short"),
        ("package_sha256", "0" * 63),
        ("package_bytes", 0),
    ):
        broken = dict(raw)
        broken[key] = bad
        with pytest.raises(ValueError):
            RestoreContinuityTransition.from_dict(broken)
    extra = dict(raw)
    extra["extra"] = 1
    with pytest.raises(ValueError):
        RestoreContinuityTransition.from_dict(extra)
    with pytest.raises(ValueError):
        SnapshotContinuity(state="archive", has_profile=True)

    target = _runtime(tmp_path / "target")
    try:
        _initialize(target)
        with pytest.raises(TypeError):
            RestoreCore(target, continuity_sink=object())
    finally:
        target.dispose()


def _restore_reopen(target, package, ledger):
    core = RestoreCore(
        target,
        app_version=APP_VERSION,
        source_identity=SOURCE_IDENTITY,
        continuity_sink=ledger,
    )
    op, _preview, prepared = _preview_prepare(core, package)
    installed = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
    assert installed.state == "installed_retired"
    assert core.reopen().state == "reopened"
    return core, op


def _cold_recovered(root: Path, package, ledger):
    target = _runtime(root)
    _initialize(target, display_name="冷恢复目标")

    def crash(stage: str) -> None:
        if stage == "after_installed_journal":
            raise _Crash(stage)

    core = RestoreCore(
        target,
        app_version=APP_VERSION,
        source_identity=SOURCE_IDENTITY,
        continuity_sink=ledger,
        fault_injector=crash,
    )
    op, _preview, prepared = _preview_prepare(core, package)
    with pytest.raises(_Crash):
        core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
    assert ledger.names() == ["pending"]
    transition = core.continuity_transition(op)
    assert transition is not None
    target.dispose()
    reopened = LocalRuntime(target.data_dir, credential_root=target.credential_root)
    reopened.prepare()
    assert reopened.restore_notice["state"] == "installed"
    assert reopened.restore_continuity is not None
    return reopened, op, transition, ledger


def test_same_operation_concurrent_commit_calls_sink_once_without_self_wait(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    package = tmp_path / "source.kgmbackup"
    try:
        _initialize(source, display_name="并发来源")
        for index in range(3):
            _set_display(source, f"并发来源{index}")
        _snapshot(source, package)
    finally:
        source.dispose()

    target = _runtime(tmp_path / "target")
    try:
        _initialize(target, display_name="并发目标")
        ledger = _FakeLedger()
        core, op = _restore_reopen(target, package, ledger)
        entered, resume = ledger.block_commit()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(core.confirm_host_rebuilt, op)
            assert entered.wait(8.0)
            second = pool.submit(core.confirm_host_rebuilt, op)
            time.sleep(0.15)
            resume.set()
            first_result = first.result(timeout=15.0)
            second_result = second.result(timeout=15.0)
        assert first_result.state == "committed"
        assert second_result.state == "committed"
        assert ledger.names() == [
            "pending",
            "installed",
            "reopened",
            "committed",
        ]
        assert ledger.generation == 2
        assert ledger.pending is False
        assert ledger.adopted == core.continuity_transition(op)
        assert ledger.coverage is None
        assert core.confirm_host_rebuilt(op).state == "committed"
        assert ledger.names().count("committed") == 1

        # Same-thread re-entry from the sink must not self-wait or re-enter
        # the external side effect.
        reentrant_target = _runtime(tmp_path / "reentrant-target")
        try:
            _initialize(reentrant_target, display_name="重入目标")
            reentrant = _ReentrantLedger()
            reentrant_core, reentrant_op = _restore_reopen(
                reentrant_target, package, reentrant
            )
            reentrant.core = reentrant_core
            reentrant.op = reentrant_op
            assert (
                reentrant_core.confirm_host_rebuilt(reentrant_op).state
                == "committed"
            )
            assert reentrant.inner_state == "pending"
            assert reentrant.names().count("committed") == 1
            assert reentrant.generation == 2
        finally:
            reentrant_target.dispose()
    finally:
        target.dispose()


class _ReentrantLedger(_FakeLedger):
    def __init__(self) -> None:
        super().__init__()
        self.core = None
        self.op = None
        self.inner_state: str | None = None

    def restore_committed(self, transition: RestoreContinuityTransition) -> None:
        if self.core is not None and self.inner_state is None:
            self.inner_state = self.core.confirm_host_rebuilt(self.op).state
        super().restore_committed(transition)


def test_close_waits_for_inflight_commit_and_then_invalidates_callback(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    package = tmp_path / "source.kgmbackup"
    try:
        _initialize(source, display_name="关闭并发来源")
        _set_display(source, "关闭并发来源二")
        _snapshot(source, package)
    finally:
        source.dispose()

    target = _runtime(tmp_path / "target")
    try:
        _initialize(target, display_name="关闭并发目标")
        ledger = _FakeLedger()
        core, op = _restore_reopen(target, package, ledger)
        entered, resume = ledger.block_commit()
        with ThreadPoolExecutor(max_workers=2) as pool:
            ack = pool.submit(core.confirm_host_rebuilt, op)
            assert entered.wait(8.0)
            closing = pool.submit(target.close_engine_keep_lock)
            time.sleep(0.15)
            assert closing.done() is False
            resume.set()
            ack_result = ack.result(timeout=15.0)
            closing.result(timeout=15.0)
        assert ack_result.state == "committed"
        assert target.prepared is False
        assert ledger.names().count("committed") == 1
        assert ledger.generation == 2
        assert core.confirm_host_rebuilt(op).state == "stale"
        assert ledger.names().count("committed") == 1
    finally:
        target.dispose()


def test_engine_reopen_and_same_runtime_reinstall_invalidate_old_core(
    tmp_path,
):
    source = _runtime(tmp_path / "source")
    p3 = tmp_path / "n3.kgmbackup"
    p4 = tmp_path / "n4.kgmbackup"
    try:
        _initialize(source, display_name="失效来源")
        for index in range(3):
            _set_display(source, f"失效来源{index}")
        r3 = _snapshot(source, p3)
        _set_display(source, "失效来源四")
        r4 = _snapshot(source, p4)
    finally:
        source.dispose()

    # Engine retire + reopen on the same runtime invalidates the old core.
    target = _runtime(tmp_path / "retired")
    try:
        _initialize(target, display_name="退休目标")
        ledger = _FakeLedger()
        core, op = _restore_reopen(target, p3, ledger)
        target.close_engine_keep_lock()
        target.reopen_after_restore()
        target.launch_id = str(uuid.uuid4())
        assert core.confirm_host_rebuilt(op).state == "stale"
        assert core.confirm_host_rebuilt(op).state == "stale"
        assert ledger.names() == ["pending", "installed", "reopened"]
        assert ledger.generation == 1
        assert ledger.adopted is None
        assert _state(target.db_path)["lineage_id"] == r3.lineage_id
    finally:
        target.dispose()

    # A different or identical package installed by another RestoreCore on
    # the same runtime invalidates the old core, even with the same F/N/path.
    for label, second_package, expected in (
        ("different", p4, r4),
        ("same", p3, r3),
    ):
        target = _runtime(tmp_path / label)
        try:
            _initialize(target, display_name=f"替换目标{label}")
            old_ledger = _FakeLedger()
            old_core, old_op = _restore_reopen(target, p3, old_ledger)
            new_ledger = _FakeLedger()
            new_core, new_op = _restore_reopen(
                target, second_package, new_ledger
            )
            assert old_core.confirm_host_rebuilt(old_op).state == "stale"
            assert old_ledger.names() == [
                "pending",
                "installed",
                "reopened",
            ]
            assert old_ledger.generation == 1
            assert new_core.confirm_host_rebuilt(new_op).state == "committed"
            assert new_ledger.generation == 2
            assert old_core.confirm_host_rebuilt(old_op).state == "stale"
            assert old_ledger.names() == [
                "pending",
                "installed",
                "reopened",
            ]
            assert _state(target.db_path)["lineage_id"] == expected.lineage_id
            assert _state(target.db_path)["change_seq"] == expected.change_seq
        finally:
            target.dispose()

    # Even an old core that already committed is not allowed to re-commit
    # after a newer restore replaced the runtime generation.
    target = _runtime(tmp_path / "committed-then-replaced")
    try:
        _initialize(target, display_name="已提交再替换")
        old_ledger = _FakeLedger()
        old_core, old_op = _restore_reopen(target, p3, old_ledger)
        assert old_core.confirm_host_rebuilt(old_op).state == "committed"
        assert old_ledger.generation == 2
        new_ledger = _FakeLedger()
        new_core, new_op = _restore_reopen(target, p3, new_ledger)
        assert new_core.confirm_host_rebuilt(new_op).state == "committed"
        assert new_ledger.generation == 2
        assert old_ledger.names().count("committed") == 1
        assert old_core.confirm_host_rebuilt(old_op).state == "stale"
        assert old_ledger.names().count("committed") == 1
        assert old_ledger.generation == 2
    finally:
        target.dispose()


def _source_p3(tmp_path):
    source = _runtime(tmp_path / "source")
    package = tmp_path / "source-p3.kgmbackup"
    try:
        _initialize(source, display_name="冷恢复来源")
        for index in range(3):
            _set_display(source, f"冷恢复来源{index}")
        result = _snapshot(source, package)
        return package, result
    finally:
        source.dispose()


def test_stale_core_cannot_promote_newer_staged_continuity(tmp_path):
    package, snapshot = _source_p3(tmp_path)

    # A new install staged on the same runtime replaces the old commit
    # candidate, even before the new core reopens.  The old core cannot
    # commit during that window, and the new core still lands once.
    target = _runtime(tmp_path / "insertion")
    try:
        _initialize(target, display_name="插入窗口目标")
        old_ledger = _FakeLedger()
        old_core = RestoreCore(
            target,
            app_version=APP_VERSION,
            source_identity=SOURCE_IDENTITY,
            continuity_sink=old_ledger,
        )
        old_op, _old_preview, old_ready = _preview_prepare(
            old_core, package
        )
        assert (
            old_core.install(
                old_ready, hooks=_Hooks(), cancel=threading.Event()
            ).state
            == "installed_retired"
        )
        assert old_core.reopen().state == "reopened"
        assert old_ledger.names() == ["pending", "installed", "reopened"]

        new_ledger = _FakeLedger()
        new_core = RestoreCore(
            target,
            app_version=APP_VERSION,
            source_identity=SOURCE_IDENTITY,
            continuity_sink=new_ledger,
        )
        new_op, _new_preview, new_ready = _preview_prepare(
            new_core, package
        )
        new_installed = new_core.install(
            new_ready, hooks=_Hooks(), cancel=threading.Event()
        )
        assert new_installed.state == "installed_retired", new_installed
        assert target.prepared is False
        assert old_core.confirm_host_rebuilt(old_op).state == "stale"
        assert old_ledger.names() == ["pending", "installed", "reopened"]
        assert old_ledger.generation == 1
        assert new_ledger.names() == ["pending", "installed"]

        assert new_core.reopen().state == "reopened"
        assert target.prepared is True
        assert new_core.confirm_host_rebuilt(new_op).state == "committed"
        assert new_ledger.generation == 2
        assert new_ledger.names().count("committed") == 1
        assert old_core.confirm_host_rebuilt(old_op).state == "stale"
        assert old_ledger.generation == 1
        assert "committed" not in old_ledger.names()
        assert _state(target.db_path)["lineage_id"] == snapshot.lineage_id
        assert _state(target.db_path)["change_seq"] == snapshot.change_seq
    finally:
        target.dispose()

    # At the runtime seam, a stale core's reopen cannot promote a newer
    # staged token or open the engine ahead of the legitimate owner.
    staged = _runtime(tmp_path / "insertion-stage")
    try:
        _initialize(staged, display_name="插入窗口二")
        old_ledger = _FakeLedger()
        old_core = RestoreCore(
            staged,
            app_version=APP_VERSION,
            source_identity=SOURCE_IDENTITY,
            continuity_sink=old_ledger,
        )
        old_op, _old_preview, old_ready = _preview_prepare(
            old_core, package
        )
        assert (
            old_core.install(
                old_ready, hooks=_Hooks(), cancel=threading.Event()
            ).state
            == "installed_retired"
        )
        assert staged.prepared is False
        transition = old_core.continuity_transition(old_op)
        assert transition is not None
        new_op = uuid.uuid4().hex
        staged_transition = RestoreContinuityTransition.from_dict(
            {**transition.as_dict(), "operation_id": new_op}
        )
        new_capability = staged.stage_restore_continuity(
            new_op, staged_transition
        )
        stale_reopen = old_core.reopen()
        assert stale_reopen.state == "reopen_failed"
        assert staged.prepared is False
        assert old_ledger.names() == ["pending", "installed", "failed"]
        reopened = staged.reopen_after_restore(
            continuity_capability=new_capability
        )
        assert reopened.state == "current"
        assert staged.prepared is True
        assert old_core.confirm_host_rebuilt(old_op).state == "stale"
        assert old_ledger.generation == 1
    finally:
        staged.dispose()


def test_cold_recovered_concurrent_multi_core_compat_single_commit(
    tmp_path,
):
    package, snapshot = _source_p3(tmp_path)
    root = tmp_path / "cold-concurrent"
    runtime, op, transition, recover_ledger = _cold_recovered(
        root, package, _FakeLedger()
    )
    try:
        first = RestoreCore(
            runtime,
            app_version=APP_VERSION,
            continuity_sink=recover_ledger,
        )
        second = RestoreCore(
            runtime,
            app_version=APP_VERSION,
            continuity_sink=recover_ledger,
        )
        assert first.confirm_host_rebuilt(op).state == "stale"
        entered, resume = recover_ledger.block_commit()
        with ThreadPoolExecutor(max_workers=3) as pool:
            a = pool.submit(first.confirm_recovered_host_rebuilt, op)
            assert entered.wait(8.0)
            b = pool.submit(first.confirm_recovered_host_rebuilt, op)
            c = pool.submit(second.confirm_recovered_host_rebuilt, op)
            time.sleep(0.15)
            resume.set()
            states = [
                a.result(timeout=15.0).state,
                b.result(timeout=15.0).state,
                c.result(timeout=15.0).state,
            ]
        assert states == ["committed", "committed", "committed"]
        assert recover_ledger.names().count("committed") == 1
        assert recover_ledger.generation == 2
        assert recover_ledger.adopted == transition
        assert recover_ledger.coverage is None
        assert first.confirm_recovered_host_rebuilt(op).state == "committed"
        assert second.confirm_recovered_host_rebuilt(op).state == "committed"
        assert recover_ledger.names().count("committed") == 1
        assert _state(runtime.db_path)["lineage_id"] == snapshot.lineage_id
        assert _state(runtime.db_path)["change_seq"] == snapshot.change_seq

        # Sequential two-core confirmation on another cold root also lands once.
        root2 = tmp_path / "cold-twocores"
        cold2, op2, _transition2, ledger2 = _cold_recovered(
            root2, package, _FakeLedger()
        )
        try:
            core_a = RestoreCore(
                cold2, app_version=APP_VERSION, continuity_sink=ledger2
            )
            core_b = RestoreCore(
                cold2, app_version=APP_VERSION, continuity_sink=ledger2
            )
            assert (
                core_a.confirm_recovered_host_rebuilt(op2).state
                == "committed"
            )
            assert (
                core_b.confirm_recovered_host_rebuilt(op2).state
                == "committed"
            )
            assert (
                core_a.confirm_recovered_host_rebuilt(op2).state
                == "committed"
            )
            assert ledger2.names().count("committed") == 1
            assert ledger2.generation == 2
            assert ledger2.pending is False
        finally:
            cold2.dispose()
    finally:
        runtime.dispose()


def test_cold_recovered_invalidated_by_retire_reinstall_and_retryable_failure(
    tmp_path,
):
    package, snapshot = _source_p3(tmp_path)

    # Retiring/reopening the engine invalidates a cold recovered token.
    retired, op_retired, _transition, ledger = _cold_recovered(
        tmp_path / "cold-retired", package, _FakeLedger()
    )
    try:
        core = RestoreCore(
            retired, app_version=APP_VERSION, continuity_sink=ledger
        )
        retired.close_engine_keep_lock()
        retired.reopen_after_restore()
        assert (
            core.confirm_recovered_host_rebuilt(op_retired).state == "stale"
        )
        assert ledger.names() == ["pending"]
    finally:
        retired.dispose()

    # Reinstalling the same package in-process on the same runtime replaces
    # the recovered operation; old cold cores cannot commit the old token.
    again, op_again, _transition_again, old_ledger = _cold_recovered(
        tmp_path / "cold-again", package, _FakeLedger()
    )
    try:
        old_a = RestoreCore(
            again, app_version=APP_VERSION, continuity_sink=old_ledger
        )
        old_b = RestoreCore(
            again, app_version=APP_VERSION, continuity_sink=old_ledger
        )
        new_ledger = _FakeLedger()
        new_core, new_op = _restore_reopen(again, package, new_ledger)
        assert new_core.confirm_host_rebuilt(new_op).state == "committed"
        assert new_ledger.names().count("committed") == 1
        assert old_a.confirm_recovered_host_rebuilt(op_again).state == "stale"
        assert old_b.confirm_recovered_host_rebuilt(op_again).state == "stale"
        assert old_ledger.names() == ["pending"]
        assert _state(again.db_path)["lineage_id"] == snapshot.lineage_id
        assert _state(again.db_path)["change_seq"] == snapshot.change_seq
    finally:
        again.dispose()

    # A failed first commit stays pending; only an explicit later call retries
    # and succeeds, after which other cores observe idempotent committed.
    retry_root = tmp_path / "cold-retry"
    retry_runtime, op_retry, _transition_retry, ledger = _cold_recovered(
        retry_root, package, _FakeLedger()
    )
    try:
        ledger.fail["restore_committed"] = 1
        first = RestoreCore(
            retry_runtime, app_version=APP_VERSION, continuity_sink=ledger
        )
        second = RestoreCore(
            retry_runtime, app_version=APP_VERSION, continuity_sink=ledger
        )
        entered, resume = ledger.block_commit()
        with ThreadPoolExecutor(max_workers=2) as pool:
            primary = pool.submit(
                first.confirm_recovered_host_rebuilt, op_retry
            )
            assert entered.wait(8.0)
            waiter = pool.submit(
                second.confirm_recovered_host_rebuilt, op_retry
            )
            time.sleep(0.15)
            resume.set()
            failed = primary.result(timeout=15.0)
            observed = waiter.result(timeout=15.0)
        assert failed.state == "pending"
        assert observed.state == "pending"
        assert ledger.names() == ["pending", "committed"]
        assert ledger.generation == 1
        ledger.commit_entered = None
        ledger.commit_resume = None
        retried = second.confirm_recovered_host_rebuilt(op_retry)
        assert retried.state == "committed"
        assert ledger.names() == ["pending", "committed", "committed"]
        assert ledger.generation == 2
        assert first.confirm_recovered_host_rebuilt(op_retry).state == "committed"
        assert ledger.names().count("committed") == 2
        assert ledger.coverage is None
    finally:
        retry_runtime.dispose()
