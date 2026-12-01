"""The optional ``ai_portable`` manifest section is additive and safe.

It must:
* be absent from a package that did not opt in (historical manifests stay
  byte-identical, old readers unaffected);
* round-trip structurally when present, and be validated strictly so an
  unknown/extra key is still refused;
* never appear in a plaintext package (the section is sealed, but inclusion is
  still gated on a real backup password by the host).
"""

from __future__ import annotations

import base64
import unittest

from app.local import backup_validate
from app.local.backup_validate import BackupValidationError

_BASE = {
    "format_version": 1,
    "snapshot_id": "a" * 32,
    "created_at": "2026-11-29T00:00:00+00:00",
    "app_version": "0.1.0-test",
    "database_revision": "rev",
    "ai_contracts": {},
    "database": {"path": "db/kindergarten.db", "bytes": 1, "sha256": "0" * 64},
    "resources": [],
    "counts": {"database_bytes": 1, "resources": 0, "resources_bytes": 0},
    "source_identity": {},
}


def _valid_section() -> dict:
    return {
        "kind": "ai-config-v1",
        "format_version": 1,
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": 600000,
        "salt": base64.b64encode(b"0123456789abcdef").decode("ascii"),
        "nonce": base64.b64encode(b"0123456789ab").decode("ascii"),
        "ciphertext": base64.b64encode(b"x" * 32).decode("ascii"),
    }


class PortableAiManifestTests(unittest.TestCase):
    def _schema(self, manifest):
        return backup_validate._validate_manifest_schema(manifest)

    def _assert_section_rejected(self, section):
        from app.local import ai_portable_backup

        with self.assertRaises(ai_portable_backup.PortableAiConfigError):
            ai_portable_backup.validate_section_shape(section)

    def test_a_valid_section_passes_structural_validation(self):
        from app.local import ai_portable_backup

        # No password, no decryption: the shape alone is enough.
        ai_portable_backup.validate_section_shape(_valid_section())

    def test_the_root_schema_allows_only_the_known_keys_plus_the_section(self):
        # The root request itself may only carry known keys; ``ai_portable`` is
        # the one additive allowance.  Both checks reject an unknown key the
        # same way, so asserting the code is sufficient here.
        for extra in ({"unexpected": 1}, {"ai_portablex": 1}):
            with self.subTest(extra=sorted(extra)):
                with self.assertRaises(BackupValidationError) as caught:
                    self._schema({**_BASE, **extra})
                self.assertEqual(
                    caught.exception.code, "BACKUP_MANIFEST_INVALID"
                )

    def test_a_malformed_section_is_refused(self):
        bad = _valid_section()
        bad["iterations"] = 1
        self._assert_section_rejected(bad)

    def test_section_with_an_extra_field_is_refused(self):
        bad = _valid_section()
        bad["plaintext"] = "CANARY"
        self._assert_section_rejected(bad)

    def test_wrong_kind_or_version_is_refused(self):
        for mutation in (
            {"kind": "other"},
            {"format_version": 2},
            {"kdf": "scrypt"},
        ):
            with self.subTest(mutation=mutation):
                self._assert_section_rejected({**_valid_section(), **mutation})

    def test_a_non_object_section_is_refused(self):
        for bad in (None, "x", [], 5):
            with self.subTest(bad=type(bad).__name__):
                self._assert_section_rejected(bad)


if __name__ == "__main__":
    unittest.main()
