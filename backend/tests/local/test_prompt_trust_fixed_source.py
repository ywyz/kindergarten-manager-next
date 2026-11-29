"""Prompt package trust stays a fixed, signature-verified release source.

The desktop must only read the packaged trust configuration: no environment
variable, page field or runtime toggle may redirect the prompt source, and an
unsigned/tampered package is always refused.  These are static/pure checks on
the trust model — no network and no real signing key.
"""

from __future__ import annotations

import base64
import json
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import app.local.prompt_package as pp


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


class PromptTrustFixedSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = (
            pp.PACKAGED_SOURCE_URL,
            pp.PACKAGED_KEY_ID,
            pp.PACKAGED_PUBLIC_KEY_B64,
            pp.PACKAGED_CHANNEL,
        )

    def tearDown(self) -> None:
        (
            pp.PACKAGED_SOURCE_URL,
            pp.PACKAGED_KEY_ID,
            pp.PACKAGED_PUBLIC_KEY_B64,
            pp.PACKAGED_CHANNEL,
        ) = self._saved

    def _set_trust(self, source: str, key: bytes, key_id="kgm-test", channel=""):
        pp.PACKAGED_SOURCE_URL = source
        pp.PACKAGED_KEY_ID = key_id
        pp.PACKAGED_PUBLIC_KEY_B64 = _b64(key)
        pp.PACKAGED_CHANNEL = channel

    def test_source_build_has_no_remote_trust_and_fails_closed(self):
        pp.PACKAGED_SOURCE_URL = ""
        pp.PACKAGED_KEY_ID = ""
        pp.PACKAGED_PUBLIC_KEY_B64 = ""
        pp.PACKAGED_CHANNEL = ""
        trust = pp.packaged_trust()
        self.assertFalse(trust.configured)
        self.assertIsNone(trust.source_url)

    def test_a_broken_key_configuration_is_unconfigured_not_a_fallback(self):
        pp.PACKAGED_SOURCE_URL = "https://manager-next.ywyz.tech"
        pp.PACKAGED_KEY_ID = "kgm-test"
        # Not a valid 32-byte Ed25519 key.
        pp.PACKAGED_PUBLIC_KEY_B64 = _b64(b"short")
        pp.PACKAGED_CHANNEL = "stable"
        trust = pp.packaged_trust()
        self.assertFalse(trust.configured)
        self.assertEqual(trust.keys, {})

    def test_an_unknown_channel_fails_closed(self):
        key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        self._set_trust(
            "https://manager-next.ywyz.tech", key, channel="nightly"
        )
        trust = pp.packaged_trust()
        self.assertFalse(trust.configured)

    def test_a_fixed_https_source_with_a_valid_key_is_configured(self):
        key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        self._set_trust(
            "https://manager-next.ywyz.tech", key, channel="stable"
        )
        trust = pp.packaged_trust()
        self.assertTrue(trust.configured)
        self.assertEqual(trust.source_url, "https://manager-next.ywyz.tech")
        self.assertEqual(trust.channel, "stable")

    def test_a_tampered_package_is_refused(self):
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes_raw()
        self._set_trust(
            "https://manager-next.ywyz.tech", public, channel="stable"
        )
        trust = pp.packaged_trust()
        # A minimal document whose signature is not the real one.
        document = {
            "format_version": 1,
            "release_sequence": 1,
            "published_at": "2026-11-29T00:00:00Z",
            "min_client_version": "0.1.0",
            "max_client_version": "0.1.99",
            "notes": "synthetic",
            "key_id": "kgm-test",
            "payload_bytes": 0,
            "payload_sha256": "0" * 64,
            "payload": {},
            "signature": _b64(b"\x00" * 64),
        }
        raw = json.dumps(document).encode("utf-8")
        with self.assertRaises(pp.PromptPackageError) as caught:
            pp.verify_package(raw, trust=trust)
        # Any refusal is acceptable, but it must be a controlled
        # ``PACKAGE_*`` refusal — never an accepted package and never a raw
        # exception escaping to the caller.
        self.assertTrue(caught.exception.code.startswith("PACKAGE_"))


if __name__ == "__main__":
    unittest.main()
