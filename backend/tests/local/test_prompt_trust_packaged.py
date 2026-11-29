"""Ordinary release prompt trust is anchored in compiled code.

The approved origin/key/channel tuple lives in ``prompt_package.RELEASE_*`` and
is frozen into the executable.  The ``_internal/prompt_trust.json`` a package
ships may only *restate* that tuple: a replaced file naming another origin or
key must be refused (fail closed), and a missing file must still be configured
from the anchor.  No signing key is present anywhere in these tests.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.local.prompt_package as pp

# The official tuple, taken from desktop/e14_online_integration_test_hook.py.
OFFICIAL_SOURCE = "https://manager-next.ywyz.tech"
OFFICIAL_KEY_ID = "kgm-it-prompt-20261108"
OFFICIAL_KEY_B64 = "GOOfY/r1qhE8nxlkEq0OWKuTqyLMiuOSEloTFIAm59U="
OFFICIAL_CHANNEL = "stable"


def _record(**overrides) -> dict:
    record = {
        "source_url": OFFICIAL_SOURCE,
        "key_id": OFFICIAL_KEY_ID,
        "public_key_b64": OFFICIAL_KEY_B64,
        "channel": OFFICIAL_CHANNEL,
        "client_version": pp.PACKAGED_CLIENT_VERSION,
    }
    record.update(overrides)
    return record


class ReleaseAnchorTests(unittest.TestCase):
    def test_the_compiled_tuple_is_the_official_pinned_public_key(self):
        self.assertEqual(pp.RELEASE_SOURCE_URL, OFFICIAL_SOURCE)
        self.assertEqual(pp.RELEASE_KEY_ID, OFFICIAL_KEY_ID)
        self.assertEqual(pp.RELEASE_PUBLIC_KEY_B64, OFFICIAL_KEY_B64)
        self.assertEqual(pp.RELEASE_CHANNEL, OFFICIAL_CHANNEL)
        raw = base64.b64decode(OFFICIAL_KEY_B64)
        self.assertEqual(len(raw), 32)
        # The public key the release is signed with (raw 32 bytes).
        self.assertEqual(
            hashlib.sha256(raw).hexdigest().upper(),
            "F36DD5E81403B6A059EC95E378C8A3A73236F6D962BE88DF9CD85787E5530BA4",
        )

    def test_the_anchor_configures_trust_without_any_file(self):
        trust = pp._release_anchor()
        self.assertIsNotNone(trust)
        self.assertTrue(trust.configured)
        self.assertEqual(trust.source_url, OFFICIAL_SOURCE)
        self.assertEqual(trust.channel, OFFICIAL_CHANNEL)
        self.assertEqual(trust.key_ids, (OFFICIAL_KEY_ID,))
        self.assertEqual(
            trust.keys[OFFICIAL_KEY_ID], base64.b64decode(OFFICIAL_KEY_B64)
        )

    def test_the_anchor_is_used_for_a_frozen_package_without_a_file(self):
        with tempfile.TemporaryDirectory() as root, patch.object(
            sys, "frozen", True, create=True
        ), patch.object(sys, "_MEIPASS", str(Path(root)), create=True):
            trust = pp.packaged_trust()
        self.assertTrue(trust.configured)
        self.assertEqual(trust.source_url, OFFICIAL_SOURCE)

    def test_a_source_checkout_has_no_remote_trust(self):
        # The anchor must not leak into an ordinary developer run.
        with patch.object(sys, "frozen", False, create=True):
            trust = pp.packaged_trust()
        self.assertFalse(trust.configured)

    def test_a_malformed_anchor_fails_closed(self):
        with patch.object(pp, "RELEASE_PUBLIC_KEY_B64", "not-a-key"):
            trust = pp._release_anchor()
        self.assertFalse(trust.configured)
        self.assertEqual(trust.keys, {})


class PackagedTrustFileTests(unittest.TestCase):
    def _run_frozen(self, content: str | None, *, meipass: Path):
        with patch.object(sys, "frozen", True, create=True), patch.object(
            sys, "_MEIPASS", str(meipass), create=True
        ):
            if content is not None:
                (meipass / pp.PROMPT_TRUST_FILE_NAME).write_text(
                    content, encoding="utf-8"
                )
            return pp.packaged_trust()

    def test_a_matching_file_is_accepted(self):
        with tempfile.TemporaryDirectory() as root:
            trust = self._run_frozen(json.dumps(_record()), meipass=Path(root))
        self.assertTrue(trust.configured)
        self.assertEqual(trust.source_url, OFFICIAL_SOURCE)

    def test_a_missing_file_still_trusts_the_anchor(self):
        with tempfile.TemporaryDirectory() as root:
            trust = self._run_frozen(None, meipass=Path(root))
        self.assertTrue(trust.configured)
        self.assertEqual(trust.source_url, OFFICIAL_SOURCE)

    def test_a_replaced_origin_is_refused_and_never_trusted(self):
        # An attacker-controlled file that names their own origin and key.
        other_key = base64.b64encode(b"a" * 32).decode("ascii")
        with tempfile.TemporaryDirectory() as root:
            trust = self._run_frozen(
                json.dumps(
                    _record(
                        source_url="https://evil.example",
                        public_key_b64=other_key,
                        key_id="attacker-key",
                    )
                ),
                meipass=Path(root),
            )
        self.assertFalse(trust.configured)
        self.assertIsNone(trust.source_url)
        self.assertEqual(trust.keys, {})

    def test_a_matching_origin_but_swapped_key_is_refused(self):
        other_key = base64.b64encode(b"b" * 32).decode("ascii")
        with tempfile.TemporaryDirectory() as root:
            trust = self._run_frozen(
                json.dumps(_record(public_key_b64=other_key)),
                meipass=Path(root),
            )
        self.assertFalse(trust.configured)
        self.assertEqual(trust.keys, {})

    def test_a_changed_channel_or_client_version_is_refused(self):
        for override in (
            {"channel": "preview"},
            {"client_version": "9.9.9"},
            {"key_id": "kgm-it-prompt-OTHER"},
        ):
            with self.subTest(override=list(override)):
                with tempfile.TemporaryDirectory() as root:
                    trust = self._run_frozen(
                        json.dumps(_record(**override)), meipass=Path(root)
                    )
                self.assertFalse(trust.configured)

    def test_a_malformed_file_is_refused(self):
        for content in ("{not json", "[]", '"text"', "{}"):
            with self.subTest(content=content[:10]):
                with tempfile.TemporaryDirectory() as root:
                    trust = self._run_frozen(content, meipass=Path(root))
                self.assertFalse(trust.configured)

    def test_a_partial_file_is_refused(self):
        record = _record()
        record.pop("public_key_b64")
        with tempfile.TemporaryDirectory() as root:
            trust = self._run_frozen(json.dumps(record), meipass=Path(root))
        self.assertFalse(trust.configured)

    def test_an_extra_field_is_refused(self):
        record = _record()
        record["extra"] = "value"
        with tempfile.TemporaryDirectory() as root:
            trust = self._run_frozen(json.dumps(record), meipass=Path(root))
        self.assertFalse(trust.configured)


if __name__ == "__main__":
    unittest.main()
