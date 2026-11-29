"""Per-profile desktop preferences over the real local HTTP/SQLite stack.

The values live in ``local_desktop_preferences`` so the same SQLite archive
backup/restore path carries them to a new data root.  A second server/port with
the same archive must read the same values; another archive starts from
defaults.
"""

from __future__ import annotations

from pathlib import Path

from app.local import backup_validate
from tests.local.support import LocalTestCase, query_rows

PREF_PATH = "/api/local/todos/desktop-preferences"


class DesktopPreferencesTests(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.start_server()
        self.client = self.server.client()
        self.initialize(self.client)

    def test_defaults_roundtrip_and_second_port_same_archive(self):
        status, defaults = self.client.get(PREF_PATH)
        self.assertEqual(status, 200, defaults)
        self.assertEqual(
            defaults,
            {
                "autoSaveMinutes": 5,
                "todoSyncMinutes": 15,
                "firstRunGuideSeen": False,
                "dailyShareChoice": "unset",
                "showCompletedTodos": False,
            },
        )
        status, saved = self.client.request(
            "PUT", PREF_PATH,
            {
                "autoSaveMinutes": 10,
                "todoSyncMinutes": 30,
                "firstRunGuideSeen": True,
                "dailyShareChoice": "enabled",
                "showCompletedTodos": True,
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["autoSaveMinutes"], 10)
        self.assertEqual(saved["dailyShareChoice"], "enabled")
        self.assertNotIn(str(self.tmp_root), str(saved))
        rows = query_rows(
            self.server.runtime.db_path,
            "SELECT auto_save_minutes, daily_share_choice, "
            "first_run_guide_seen FROM local_desktop_preferences",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["auto_save_minutes"], 10)
        self.assertEqual(rows[0]["daily_share_choice"], "enabled")
        self.assertEqual(rows[0]["first_run_guide_seen"], 1)

        # A new app/server on a new random port but the same archive/profile
        # reads the archive row, never browser-local state.
        second = self.start_server(self.server.runtime)
        status, reopened = second.client().get(PREF_PATH)
        self.assertEqual(status, 200, reopened)
        self.assertEqual(reopened, saved)

    def test_invalid_values_are_bounded_and_other_archive_does_not_leak(self):
        status, saved = self.client.request(
            "PUT", PREF_PATH,
            {
                "autoSaveMinutes": 2,
                "todoSyncMinutes": 17,
                "dailyShareChoice": "unknown",
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["autoSaveMinutes"], 5)
        self.assertEqual(saved["todoSyncMinutes"], 15)
        self.assertEqual(saved["dailyShareChoice"], "unset")

        other_runtime = self.make_runtime(self.tmp_root / "other-archive")
        other_server = self.start_server(other_runtime)
        other_client = other_server.client()
        self.initialize(other_client)
        status, other = other_client.get(PREF_PATH)
        self.assertEqual(status, 200, other)
        self.assertEqual(other["autoSaveMinutes"], 5)
        self.assertEqual(other["dailyShareChoice"], "unset")
        status, first = self.client.get(PREF_PATH)
        self.assertEqual(status, 200, first)
        self.assertEqual(first["autoSaveMinutes"], 5)
        self.assertEqual(first["dailyShareChoice"], "unset")

    def test_preferences_table_is_in_the_verified_backup_schema(self):
        # The real backup validator rebuilds the canonical schema from the
        # migration chain, so an unregistered sidecar/table would refuse this
        # archive.  A current archive with the preferences row must validate.
        self.client.request("PUT", PREF_PATH, {"dailyShareChoice": "enabled"})
        self.server.stop()
        self.server.runtime.dispose()
        scratch = Path(self.tmp_root) / "schema-scratch"
        scratch.mkdir()
        facts = backup_validate.validate_database(
            self.server.runtime.db_path,
            migrate_old=False,
            require_current=True,
            scratch_dir=scratch,
        )
        self.assertEqual(facts["revision"], backup_validate.head_revision())
