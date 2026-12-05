"""Optional Nextcloud component registration (synthetic, static).

The Windows setup offers one optional component, unchecked by default. Its real
provider descriptor is installed only when selected; a neutral choice record
distinguishes an explicit deselection from a never-asked install. These tests
use temporary roots only. No network, DPAPI or real teacher directory.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.local import optional_components as oc


class _Runtime:
    def __init__(self, root: Path, credential_root: Path):
        self.optional_component_root = root
        self.credential_root = credential_root


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class OptionalComponentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="kgm-oc-")
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name) / "install"
        self.credential_root = Path(self._temp.name) / "creds"
        self.runtime = _Runtime(self.root, self.credential_root)

    def _registration(self) -> None:
        _write(
            oc.registration_path(self.runtime),
            {
                "version": 1,
                "component": "nextcloud",
                "kind": "optional-provider",
                "integrations": list(oc.INTEGRATIONS),
                "label": "Nextcloud 文件备份与待办同步",
                "external_client_installed": False,
                "external_server_installed": False,
            },
        )

    def _choice(self, enabled: bool) -> None:
        _write(
            oc.choice_path(self.runtime),
            {"version": 1, "component": "nextcloud", "enabled": enabled},
        )

    def test_selected_registration_enables_both_integrations(self):
        self._registration()
        state = oc.nextcloud_component(self.runtime)
        self.assertTrue(state["installed"])
        self.assertEqual(state["reason"], "selected")
        self.assertFalse(state["legacy"])
        self.assertEqual(set(state["integrations"]), set(oc.INTEGRATIONS))

    def test_fresh_install_without_registration_or_choice_is_absent(self):
        state = oc.nextcloud_component(self.runtime)
        self.assertFalse(state["installed"])
        self.assertEqual(state["reason"], "not_installed")
        self.assertEqual(state["integrations"], [])

    def test_explicit_deselection_is_absent_without_deleting_credentials(self):
        store = self.credential_root / oc.WEBDAV_STORE_DIR / oc.WEBDAV_STORE_FILE
        store.parent.mkdir(parents=True)
        store.write_text("{}", encoding="utf-8")
        self._choice(False)
        state = oc.nextcloud_component(self.runtime)
        self.assertFalse(state["installed"])
        self.assertEqual(state["reason"], "deselected")
        self.assertTrue(store.is_file(), "credentials are never deleted")

    def test_legacy_install_with_credentials_keeps_working(self):
        store = (
            self.credential_root
            / oc.TODO_SYNC_STORE_DIR
            / oc.TODO_SYNC_STORE_FILE
        )
        store.parent.mkdir(parents=True)
        store.write_text("{}", encoding="utf-8")
        state = oc.nextcloud_component(self.runtime)
        self.assertTrue(state["installed"])
        self.assertEqual(state["reason"], "legacy")
        self.assertTrue(state["legacy"])

    def test_app_only_update_preserves_registration_and_credentials(self):
        self._registration()
        store = self.credential_root / oc.WEBDAV_STORE_DIR / oc.WEBDAV_STORE_FILE
        store.parent.mkdir(parents=True)
        store.write_text("{}", encoding="utf-8")
        # Simulate the ZIP update replacing only <root>/app: the marker tree
        # and credential root are untouched, so the choice survives.
        app = self.root / "app"
        app.mkdir(parents=True, exist_ok=True)
        (app / "KindergartenManager.exe").write_bytes(b"MZ")
        state = oc.nextcloud_component(self.runtime)
        self.assertTrue(state["installed"])
        self.assertTrue(store.is_file())

    def test_foreign_or_broken_registration_never_enables(self):
        path = oc.registration_path(self.runtime)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not-json", encoding="utf-8")
        state = oc.nextcloud_component(self.runtime)
        self.assertFalse(state["installed"])
        path.write_text(
            json.dumps(
                {"version": 1, "component": "other", "kind": "optional-provider"}
            ),
            encoding="utf-8",
        )
        self.assertFalse(oc.nextcloud_component(self.runtime)["installed"])

    def test_deselected_choice_with_registration_still_installed(self):
        # The descriptor is authoritative: its presence means installed even if
        # a stale choice record says otherwise; the installer removes the
        # descriptor when the teacher deselects it.
        self._registration()
        self._choice(False)
        self.assertTrue(oc.nextcloud_component(self.runtime)["installed"])


if __name__ == "__main__":
    unittest.main()
