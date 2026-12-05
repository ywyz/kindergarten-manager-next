"""Restore-side re-seal of the opt-in portable AI key into a new credential root.

This exercises the *production caller* (`RestoreService._reseal_portable_ai`),
not just the helper: a restored profile whose active credential row points at a
source-machine key must get a fresh DPAPI master key + ciphertext under the
target credential root, so the provider key becomes usable on this machine.

The DPAPI layer is stubbed with a plaintext "seal" so the machine-independent
control flow (read row -> decrypt section -> write back -> verify) is what is
under test.  No real credential root is used.
"""

from __future__ import annotations

import base64
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.local import ai_portable_backup, credentials
from app.local.restore_service import RestoreCore, _PreparedRecord

PROFILE_ID = "p" * 32


class _FakeStore:
    """Minimum CredentialStore surface used by restore_section().

    The plaintext secret is kept in the ciphertext so decrypt_secret() returns
    exactly what was encrypted, exercising the production verification step.
    """

    def __init__(self, root, database_uuid):
        self.root = Path(root)

    def load_master_key(self, key_id: str) -> bytes:
        raise RuntimeError("no local master key")

    def save_master_key(self, key_id: str) -> bytes:
        return b"m" * 32

    def encrypt_secret(self, master, secret, profile_id, credential_id, key_id):
        return credentials.SavedSecret(
            key_id=key_id,
            nonce=b"n" * 12,
            ciphertext=secret.encode("utf-8") + b"\x00" * 0,
        )

    def decrypt_secret(self, master, saved, profile_id, credential_id):
        return saved.ciphertext.decode("utf-8")

    def clear_master_key(self, key_id: str) -> None:
        return None


class _KeepLocalStore(_FakeStore):
    """The target already holds the same secret under a local master key."""

    def __init__(self, root, database_uuid, secret: str):
        super().__init__(root, database_uuid)
        self.secret = secret

    def load_master_key(self, key_id: str) -> bytes:
        return b"m" * 32

    def decrypt_secret(self, master, saved, profile_id, credential_id):
        return self.secret

    def save_master_key(self, key_id: str) -> bytes:
        raise AssertionError("an existing same-secret key must not be rotated")


class _FailingStore(_FakeStore):
    """Records exactly which master keys a failed restore creates/removes."""

    def __init__(self, root, database_uuid):
        super().__init__(root, database_uuid)
        self.created: list[str] = []
        self.cleared: list[str] = []

    def save_master_key(self, key_id: str) -> bytes:
        self.created.append(key_id)
        return b"m" * 32

    def encrypt_secret(self, master, secret, profile_id, credential_id, key_id):
        raise RuntimeError("synthetic encryption refusal")

    def clear_master_key(self, key_id: str) -> None:
        self.cleared.append(key_id)


def _build_db(path: Path, *, with_row: bool = True, state: bool = True) -> None:
    connection = sqlite3.connect(str(path))
    try:
        connection.execute(
            "CREATE TABLE local_profile (id TEXT PRIMARY KEY)"
        )
        connection.execute(
            "CREATE TABLE local_ai_state ("
            "profile_id TEXT, database_uuid TEXT, current_config_version INT)"
        )
        connection.execute(
            "CREATE TABLE local_ai_config_versions ("
            "profile_id TEXT, version INT, credential_id TEXT)"
        )
        connection.execute(
            "CREATE TABLE local_ai_credentials ("
            "profile_id TEXT, id TEXT, key_id TEXT, nonce BLOB, "
            "ciphertext BLOB, state TEXT, updated_at TEXT)"
        )
        if with_row:
            connection.execute("INSERT INTO local_profile VALUES (?)", (PROFILE_ID,))
            connection.execute(
                "INSERT INTO local_ai_config_versions VALUES "
                "(?, 1, 'cred-1')",
                (PROFILE_ID,),
            )
            connection.execute(
                "INSERT INTO local_ai_credentials VALUES "
                "(?, 'cred-1', 'source-key', ?, ?, 'active', NULL)",
                (PROFILE_ID, b"o" * 12, b"x" * 16),
            )
        if state:
            connection.execute(
                "INSERT INTO local_ai_state VALUES (?, 'db-uuid-1', 1)",
                (PROFILE_ID,),
            )
        connection.commit()
    finally:
        connection.close()


def _section(password: str, secret: str) -> dict:
    import hashlib
    import secrets

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = secrets.token_bytes(ai_portable_backup.SALT_LEN)
    nonce = secrets.token_bytes(ai_portable_backup.NONCE_LEN)
    key = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, ai_portable_backup.PBKDF2_ITERATIONS
    )
    sealed = AESGCM(key).encrypt(
        nonce,
        ai_portable_backup._canonical({"api_key": secret}),
        ai_portable_backup._section_aad(),
    )
    return {
        "kind": ai_portable_backup.SECTION_KIND,
        "format_version": ai_portable_backup.FORMAT_VERSION,
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": ai_portable_backup.PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(sealed).decode("ascii"),
    }


class _Runtime:
    def __init__(self, db_path: Path, credential_root: Path):
        self.db_path = db_path
        self.credential_root = credential_root


def _service(db_path: Path, cred_root: Path) -> RestoreCore:
    service = RestoreCore.__new__(RestoreCore)
    service.runtime = _Runtime(db_path, cred_root)
    service._prepared = {}
    return service


def _record(ai_portable, password=None) -> _PreparedRecord:
    return _PreparedRecord(
        dto=None,
        paths=None,
        new_group={},
        operation_identity=(0, 0),
        snapshot_id="s" * 32,
        ai_portable=ai_portable,
        package_password=password,
    )


class RestoreResealPortableAiTests(unittest.TestCase):
    def test_reseal_writes_a_usable_key_into_the_target_root(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            cred_root = root / "credentials"
            _build_db(db_path)
            service = _service(db_path, cred_root)
            service._prepared["op-1"] = _record(
                _section("backup-pw", "sk-synthetic-source"),
                "backup-pw",
            )
            with patch.object(
                credentials, "CredentialStore", _FakeStore
            ):
                warning = service._reseal_portable_ai("op-1")
            self.assertIsNone(warning)
            # The target row now points at a fresh machine key, not the source.
            connection = sqlite3.connect(str(db_path))
            try:
                row = connection.execute(
                    "SELECT key_id, nonce, ciphertext, state "
                    "FROM local_ai_credentials WHERE id = 'cred-1'"
                ).fetchone()
            finally:
                connection.close()
            self.assertNotEqual(row[0], "source-key")
            self.assertTrue(row[0].startswith("portable-"))
            self.assertEqual(row[3], "active")

    def test_wrong_password_is_a_warning_not_a_failure(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path)
            service = _service(db_path, root / "credentials")
            service._prepared["op-1"] = _record(
                _section("correct-pw", "sk-synthetic"), "wrong-pw"
            )
            with patch.object(credentials, "CredentialStore", _FakeStore):
                warning = service._reseal_portable_ai("op-1")
            self.assertEqual(warning, "ai_key_password_mismatch")

    def test_no_portable_section_is_a_no_op(self):
        with TemporaryDirectory() as root:
            db_path = Path(root) / "kindergarten.db"
            _build_db(db_path)
            service = _service(db_path, Path(root) / "credentials")
            service._prepared["op-1"] = _record(None)
            self.assertIsNone(service._reseal_portable_ai("op-1"))

    def test_an_old_profile_without_ai_state_is_a_controlled_warning(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path, with_row=False, state=False)
            service = _service(db_path, root / "credentials")
            service._prepared["op-1"] = _record(
                _section("pw", "sk-synthetic"), "pw"
            )
            with patch.object(credentials, "CredentialStore", _FakeStore):
                warning = service._reseal_portable_ai("op-1")
            self.assertEqual(warning, "ai_key_no_target_profile")

    def test_missing_operation_record_is_a_no_op(self):
        with TemporaryDirectory() as root:
            service = _service(Path(root) / "k.db", Path(root) / "c")
            self.assertIsNone(service._reseal_portable_ai("unknown"))

    def test_restore_section_keeps_an_existing_locally_decryptable_key(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path)
            with patch.object(
                credentials,
                "CredentialStore",
                lambda _root, uuid: _KeepLocalStore(_root, uuid, "sk-existing"),
            ):
                restored = ai_portable_backup.restore_section(
                    db_path=db_path,
                    profile_id=PROFILE_ID,
                    database_uuid="db-uuid-1",
                    credential_root=root / "credentials",
                    section=_section("pw", "sk-existing"),
                    password="pw",
                )
            self.assertTrue(restored)
            connection = sqlite3.connect(str(db_path))
            try:
                key_id = connection.execute(
                    "SELECT key_id FROM local_ai_credentials WHERE id = 'cred-1'"
                ).fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(key_id, "source-key")

    def test_restore_section_refuses_a_different_target_store(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path)
            with self.assertRaises(
                ai_portable_backup.PortableAiConfigError
            ) as caught:
                ai_portable_backup.restore_section(
                    db_path=db_path,
                    profile_id=PROFILE_ID,
                    database_uuid="another-database",
                    credential_root=root / "credentials",
                    section=_section("pw", "sk-synthetic"),
                    password="pw",
                )
            self.assertEqual(caught.exception.code, "AI_PORTABLE_TARGET_MISMATCH")
            self.assertFalse((root / "credentials").exists())
            connection = sqlite3.connect(str(db_path))
            try:
                key_id = connection.execute(
                    "SELECT key_id FROM local_ai_credentials WHERE id = 'cred-1'"
                ).fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(key_id, "source-key")

    def test_a_wrong_password_writes_no_master_key_on_retry(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path)
            with self.assertRaises(
                ai_portable_backup.PortableAiConfigError
            ) as caught:
                ai_portable_backup.restore_section(
                    db_path=db_path,
                    profile_id=PROFILE_ID,
                    database_uuid="db-uuid-1",
                    credential_root=root / "credentials",
                    section=_section("correct", "sk-synthetic"),
                    password="wrong",
                )
            self.assertEqual(caught.exception.code, "AI_PORTABLE_PASSWORD_INVALID")
            self.assertFalse((root / "credentials").exists())

    def test_a_failed_reseal_cleans_only_the_new_master_key(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path)
            store = _FailingStore(root / "credentials", "db-uuid-1")
            with patch.object(
                credentials, "CredentialStore", lambda *_args: store
            ):
                with self.assertRaises(
                    ai_portable_backup.PortableAiConfigError
                ) as caught:
                    ai_portable_backup.restore_section(
                        db_path=db_path,
                        profile_id=PROFILE_ID,
                        database_uuid="db-uuid-1",
                        credential_root=root / "credentials",
                        section=_section("pw", "sk-synthetic"),
                        password="pw",
                    )
            self.assertEqual(caught.exception.code, "AI_PORTABLE_WRITE_FAILED")
            self.assertEqual(len(store.created), 1)
            self.assertTrue(store.created[0].startswith("portable-"))
            # Only the key created by this failed attempt may be removed; no
            # other credential/master key is ever touched.
            self.assertEqual(store.cleared, store.created)

    def test_build_section_refuses_a_source_identity_mismatch(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path)
            with self.assertRaises(
                ai_portable_backup.PortableAiConfigError
            ) as caught:
                ai_portable_backup.build_section(
                    db_path=db_path,
                    profile_id="q" * 32,
                    database_uuid="db-uuid-1",
                    credential_root=root / "credentials",
                    password="pw",
                )
            self.assertEqual(caught.exception.code, "AI_PORTABLE_SOURCE_MISMATCH")

    def test_build_section_without_ai_state_has_nothing_to_include(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            db_path = root / "kindergarten.db"
            _build_db(db_path, with_row=False, state=False)
            section = ai_portable_backup.build_section(
                db_path=db_path,
                profile_id=PROFILE_ID,
                database_uuid="db-uuid-1",
                credential_root=root / "credentials",
                password="pw",
            )
            self.assertIsNone(section)


if __name__ == "__main__":
    unittest.main()
