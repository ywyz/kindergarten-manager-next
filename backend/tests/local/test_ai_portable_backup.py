"""Portable AI config (including the provider key) — pure crypto contract.

The DPAPI master-key round trip and the sqlite write-back are exercised on the
real host elsewhere; here the deterministic, machine-independent parts are
pinned: the section is AES-256-GCM sealed under a PBKDF2 key from the backup
password, refuses a wrong password, refuses a tampered section, and never
contains the plaintext key or any DPAPI material.
"""

from __future__ import annotations

import base64
import unittest

from app.local import ai_portable_backup as portable


def _seal(secret: str, password: str) -> dict:
    """Build a section exactly the way ``build_section`` does, minus DPAPI."""
    import hashlib
    import secrets

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = secrets.token_bytes(portable.SALT_LEN)
    nonce = secrets.token_bytes(portable.NONCE_LEN)
    key = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, portable.PBKDF2_ITERATIONS
    )
    plaintext = portable._canonical({"api_key": secret})
    sealed = AESGCM(key).encrypt(nonce, plaintext, portable._section_aad())
    return {
        "kind": portable.SECTION_KIND,
        "format_version": portable.FORMAT_VERSION,
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": portable.PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(sealed).decode("ascii"),
    }


class PortableAiConfigCryptoTests(unittest.TestCase):
    def test_csv_key_round_trips_through_the_password_section(self):
        secret = "sk-synthetic-0123456789abcdef"
        section = _seal(secret, "synthetic-backup-password")
        self.assertEqual(
            portable.open_section(section, password="synthetic-backup-password"),
            secret,
        )

    def test_the_section_never_contains_the_plaintext_key_or_dpapi(self):
        secret = "sk-synthetic-CANARY-do-not-leak"
        section = _seal(secret, "pw")
        blob = repr(section)
        self.assertNotIn(secret, blob)
        self.assertNotIn("CANARY", blob)
        self.assertNotIn("dpapi", blob.lower())

    def test_a_wrong_password_is_a_controlled_refusal(self):
        section = _seal("sk-synthetic", "correct-password")
        with self.assertRaises(portable.PortableAiConfigError) as caught:
            portable.open_section(section, password="wrong-password")
        self.assertEqual(
            caught.exception.code, "AI_PORTABLE_PASSWORD_INVALID"
        )

    def test_a_tampered_ciphertext_is_refused(self):
        section = _seal("sk-synthetic", "pw")
        raw = bytearray(base64.b64decode(section["ciphertext"]))
        raw[0] ^= 0xFF
        section["ciphertext"] = base64.b64encode(bytes(raw)).decode("ascii")
        with self.assertRaises(portable.PortableAiConfigError):
            portable.open_section(section, password="pw")

    def test_an_unknown_format_or_kind_is_refused(self):
        section = _seal("sk-synthetic", "pw")
        for mutation in (
            {"kind": "something-else"},
            {"format_version": 99},
            {"kdf": "scrypt"},
            {"iterations": 1},
        ):
            with self.subTest(mutation=mutation):
                bad = {**section, **mutation}
                with self.assertRaises(portable.PortableAiConfigError):
                    portable.open_section(bad, password="pw")

    def test_a_non_object_section_is_refused(self):
        for bad in (None, "string", [], 42):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(portable.PortableAiConfigError):
                    portable.open_section(bad, password="pw")


if __name__ == "__main__":
    unittest.main()
