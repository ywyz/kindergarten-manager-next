"""Official 2027 calendar input and repair of existing local data.

The pinned ``chinesecalendar`` 1.11.0 covers through 2026.  These tests use
the real installed library (skipped when unavailable) for the official 2027
schedule, and a deterministic provider to simulate databases that were
persisted before this fix existed.  Registered providers must keep their
uncovered-year semantics; only real-library gaps are repaired.
"""

from __future__ import annotations

import sqlite3
import threading
import unittest
import uuid
from datetime import date

from app.local import (
    backup_incremental,
    backup_snapshot,
    backup_validate,
    calendar_repair,
)
from app.local.migrate import head_revision
from app.services import calendar_service as cal
from tests.local.support import (
    LocalTestCase,
    StaticCalendarProvider,
    execute_sql,
    query_rows,
    query_scalar,
)

REAL_VERSION = cal.library_version()


def _skip_without_real_library():
    return unittest.skipUnless(
        REAL_VERSION != "unavailable", "chinesecalendar is not installed"
    )


class Calendar2027ServicePolicyTests(unittest.TestCase):
    def tearDown(self) -> None:
        cal.reset_provider()

    def test_registered_provider_keeps_its_own_unknown_and_failure_semantics(self):
        provider = StaticCalendarProvider(
            version="fixture-unknown-2027", unknown_years={2027}
        )
        cal.register_provider(provider, provider.version)
        self.assertEqual(
            cal.default_state(date(2027, 1, 4)), (cal.UNKNOWN, provider.version)
        )

        failing = StaticCalendarProvider(
            version="fixture-fail", fail_years={2027}
        )
        cal.register_provider(failing, failing.version)
        with self.assertRaises(cal.CalendarLibraryError):
            cal.default_state(date(2027, 1, 4))

    @_skip_without_real_library()
    def test_real_library_2027_uses_the_official_schedule_only(self):
        self.assertEqual(
            cal.default_state(date(2027, 1, 4)), (cal.TEACHING, REAL_VERSION)
        )
        self.assertEqual(
            cal.default_state(date(2027, 1, 1)),
            (cal.NON_TEACHING, REAL_VERSION),
        )
        self.assertEqual(
            cal.default_state(date(2027, 2, 14)),
            (cal.TEACHING, REAL_VERSION),
        )
        # Other uncovered years remain unknown, never borrowed from 2027.
        self.assertEqual(
            cal.default_state(date(2028, 1, 3)), (cal.UNKNOWN, REAL_VERSION)
        )


@_skip_without_real_library()
class Calendar2027FallbackTests(LocalTestCase):
    def test_new_cross_year_term_and_daily_plan_creation(self):
        server = self.start_server()
        client = server.client()
        status, context = client.post(
            "/api/local/initialize",
            {
                "request_id": str(uuid.uuid4()),
                "display_name": "合成教师",
                "class_name": "中一班",
                "grade": "middle",
                "term_name": "2027 全年",
                "start_date": "2027-01-01",
                "end_date": "2027-12-31",
                "school_name": "合成幼儿园",
            },
        )
        self.assertEqual(status, 201, context)

        status, calendar = client.get(
            "/api/local/calendar?from=2027-01-01&to=2027-12-31"
        )
        self.assertEqual(status, 200, calendar)
        by_date = {item["date"]: item for item in calendar["items"]}
        expectations = {
            "2027-01-01": "non_teaching",
            "2027-01-04": "teaching",
            "2027-01-31": "teaching",
            "2027-02-05": "non_teaching",
            "2027-02-08": "non_teaching",
            "2027-02-14": "teaching",
            "2027-04-03": "non_teaching",
            "2027-04-06": "teaching",
            "2027-05-03": "non_teaching",
            "2027-05-08": "teaching",
            "2027-06-09": "non_teaching",
            "2027-06-10": "teaching",
            "2027-09-15": "non_teaching",
            "2027-09-26": "teaching",
            "2027-10-01": "non_teaching",
            "2027-10-08": "teaching",
            "2027-10-09": "teaching",
            "2027-12-31": "teaching",
        }
        for day, state in expectations.items():
            with self.subTest(day=day):
                self.assertEqual(by_date[day]["effective_state"], state)
                self.assertEqual(
                    by_date[day]["date_eligible"], state == "teaching"
                )

        persisted = {
            row["date"]: row
            for row in query_rows(
                server.runtime.db_path,
                "SELECT date, base_library_version FROM local_calendar_days "
                "WHERE date IN ('2027-01-01', '2027-01-04')",
            )
        }
        for row in persisted.values():
            self.assertEqual(row["base_library_version"], REAL_VERSION)

        status, plan = client.post(
            "/api/daily-plans", {"plan_date": "2027-01-04"}
        )
        self.assertEqual(status, 201, plan)
        self.assertEqual(plan["week_number"], 2)
        status, holiday = client.post(
            "/api/daily-plans", {"plan_date": "2027-01-01"}
        )
        self.assertEqual(status, 422, holiday)
        self.assertEqual(holiday["error"]["code"], "DATE_NOT_ELIGIBLE")

    def test_existing_unknown_term_appends_revisions_and_preserves_history(self):
        provider = StaticCalendarProvider(
            version=REAL_VERSION, unknown_years={2027}
        )
        cal.register_provider(provider, provider.version)
        self.addCleanup(cal.reset_provider)
        server = self.start_server()
        client = server.client()
        status, context = client.post(
            "/api/local/initialize",
            {
                "request_id": str(uuid.uuid4()),
                "display_name": "合成教师",
                "class_name": "中一班",
                "grade": "middle",
                "term_name": "跨年学期",
                "start_date": "2026-12-28",
                "end_date": "2027-01-10",
                "school_name": "合成幼儿园",
            },
        )
        self.assertEqual(status, 201, context)
        term_id = context["terms"][0]["id"]
        old_revision_id = context["terms"][0]["current_calendar_revision_id"]

        def create_plan(anchor: str) -> str:
            status, preview = client.post(
                "/api/weekly-plans/create-preview",
                {"term_id": term_id, "week_anchor_date": anchor},
            )
            self.assertEqual(status, 200, preview)
            status, created = client.post(
                "/api/weekly-plans",
                {
                    "request_id": str(uuid.uuid4()),
                    "term_id": term_id,
                    "week_anchor_date": anchor,
                    "expected_config_version": preview["expected_config_version"],
                    "context_token": preview["create_token"],
                },
            )
            self.assertEqual(status, 201, created)
            return created["weekly_plan_id"]

        def save_theme(plan_id: str, version: int, theme: str, request_id: str):
            status, saved = client.patch(
                f"/api/weekly-plans/{plan_id}",
                {
                    "request_id": request_id,
                    "expected_draft_version": version,
                    "patch": {"theme": theme},
                },
            )
            self.assertEqual(status, 200, saved)
            return saved

        status, calendar = client.get(
            "/api/local/calendar?from=2027-01-04&to=2027-01-04"
        )
        self.assertEqual(status, 200, calendar)
        self.assertEqual(
            calendar["items"][0]["effective_state"], cal.UNKNOWN
        )

        affected_plan = create_plan("2027-01-04")
        save_request = str(uuid.uuid4())
        saved = save_theme(affected_plan, 1, "修复前主题", save_request)
        self.assertEqual(saved["draft"]["version"], 2)
        status, confirm_target = client.post(
            f"/api/weekly-plans/{affected_plan}/confirmation-preview",
            {"expected_draft_version": 2},
        )
        self.assertEqual(status, 200, confirm_target)
        status, confirmed = client.post(
            f"/api/weekly-plans/{affected_plan}/confirm",
            {
                "request_id": str(uuid.uuid4()),
                "expected_draft_version": 2,
                "context_token": confirm_target["preview_token"],
                "ack_missing": True,
                "ack_stale": True,
                "note": None,
                "source_confirmation_id": None,
            },
        )
        self.assertEqual(status, 200, confirmed)

        # Week 2026-12-28..2027-01-03 only turns unknown holidays into rest;
        # its draft already has those states and must not be rewritten.
        stable_plan = create_plan("2026-12-28")
        stable_saved = save_theme(stable_plan, 1, "不受影响", str(uuid.uuid4()))
        self.assertEqual(stable_saved["draft"]["version"], 2)

        # Preserve an administrator exception on the old revision.  The repair
        # copies it into the appended revision instead of editing this snapshot.
        execute_sql(
            server.runtime.db_path,
            "UPDATE local_calendar_days SET override_state = 'non_teaching', "
            "override_reason = '教师停课', effective_state = 'non_teaching' "
            "WHERE revision_id = ? AND date = '2027-01-06'",
            (old_revision_id,),
        )

        db = server.runtime.db_path
        old_revision_header = query_rows(
            db,
            "SELECT * FROM local_calendar_revisions WHERE id = ?",
            (old_revision_id,),
        )
        old_calendar = query_rows(
            db,
            "SELECT revision_id, date, base_state, base_library_version, "
            "override_state, override_reason, effective_state "
            "FROM local_calendar_days WHERE revision_id = ? ORDER BY date",
            (old_revision_id,),
        )
        old_contents = query_rows(
            db,
            "SELECT id, weekly_plan_id, version, schema_version, content_json, "
            "content_hash, editor_profile_id, created_at "
            "FROM local_weekly_plan_contents WHERE weekly_plan_id IN (?, ?) "
            "ORDER BY weekly_plan_id, version",
            (affected_plan, stable_plan),
        )
        old_confirmations = query_rows(
            db,
            "SELECT id, weekly_plan_id, version, draft_id, draft_version, "
            "schema_version, snapshot_json, snapshot_hash, facts_json, facts_hash "
            "FROM local_weekly_plan_confirmations ORDER BY weekly_plan_id, version",
        )
        old_operations = query_rows(
            db, "SELECT * FROM local_weekly_plan_operations ORDER BY id"
        )

        def full_backup(runtime, name: str):
            path = self.tmp_root / name
            backup_snapshot.SnapshotService(
                runtime,
                app_version="2027-repair-test",
                source_identity={"commit": "test", "tree": "repair"},
            ).create(
                path,
                password=None,
                cancel=threading.Event(),
            )
            return path

        pre_repair_full = full_backup(server.runtime, "pre-repair.kgmbackup")

        server.stop()
        server.runtime.dispose()
        cal.reset_provider()

        reopened = self.make_runtime()
        server = self.start_server(reopened)
        client = server.client()
        self.assertIsNone(reopened.calendar_repair_error)
        new_revision_id = query_scalar(
            reopened.db_path,
            "SELECT current_calendar_revision_id FROM local_terms WHERE id = ?",
            (term_id,),
        )
        self.assertNotEqual(new_revision_id, old_revision_id)
        self.assertEqual(
            query_scalar(
                reopened.db_path,
                "SELECT revision_no FROM local_calendar_revisions WHERE id = ?",
                (new_revision_id,),
            ),
            2,
        )
        self.assertEqual(
            query_scalar(
                reopened.db_path,
                "SELECT library_version FROM local_calendar_revisions WHERE id = ?",
                (new_revision_id,),
            ),
            REAL_VERSION,
        )

        # Original calendar header/rows, contents, confirmations and receipts
        # are byte-for-byte unchanged.
        self.assertEqual(
            old_revision_header,
            query_rows(
                reopened.db_path,
                "SELECT * FROM local_calendar_revisions WHERE id = ?",
                (old_revision_id,),
            ),
        )
        self.assertEqual(
            old_calendar,
            query_rows(
                reopened.db_path,
                "SELECT revision_id, date, base_state, base_library_version, "
                "override_state, override_reason, effective_state "
                "FROM local_calendar_days WHERE revision_id = ? ORDER BY date",
                (old_revision_id,),
            ),
        )
        current_contents = query_rows(
            reopened.db_path,
            "SELECT id, weekly_plan_id, version, schema_version, content_json, "
            "content_hash, editor_profile_id, created_at "
            "FROM local_weekly_plan_contents WHERE weekly_plan_id IN (?, ?) "
            "ORDER BY weekly_plan_id, version",
            (affected_plan, stable_plan),
        )
        for original in old_contents:
            self.assertIn(original, current_contents)
        self.assertEqual(
            old_confirmations,
            query_rows(
                reopened.db_path,
                "SELECT id, weekly_plan_id, version, draft_id, draft_version, "
                "schema_version, snapshot_json, snapshot_hash, facts_json, facts_hash "
                "FROM local_weekly_plan_confirmations ORDER BY weekly_plan_id, version",
            ),
        )
        self.assertEqual(
            old_operations,
            query_rows(
                reopened.db_path,
                "SELECT * FROM local_weekly_plan_operations ORDER BY id",
            ),
        )

        new_rows = {
            row["date"]: row
            for row in query_rows(
                reopened.db_path,
                "SELECT revision_id, date, base_state, base_library_version, "
                "override_state, override_reason, effective_state "
                "FROM local_calendar_days WHERE revision_id = ? ORDER BY date",
                (new_revision_id,),
            )
        }
        self.assertEqual(len(new_rows), 14)
        self.assertEqual(new_rows["2026-12-28"]["effective_state"], "teaching")
        self.assertEqual(new_rows["2027-01-01"]["effective_state"], "non_teaching")
        self.assertEqual(new_rows["2027-01-04"]["effective_state"], "teaching")
        self.assertEqual(new_rows["2027-01-06"]["override_state"], "non_teaching")
        self.assertEqual(new_rows["2027-01-06"]["override_reason"], "教师停课")
        self.assertEqual(new_rows["2027-01-06"]["effective_state"], "non_teaching")
        self.assertEqual(
            new_rows["2027-01-04"]["base_library_version"], REAL_VERSION
        )

        # Only the affected week gets a new current draft; the holiday-only
        # week keeps its existing version and remains readable against the old
        # revision it was created from.
        status, affected = client.get(f"/api/weekly-plans/{affected_plan}")
        self.assertEqual(status, 200, affected)
        self.assertEqual(affected["draft"]["version"], 3)
        self.assertEqual(affected["draft"]["content"]["theme"], "修复前主题")
        self.assertEqual(
            affected["draft"]["content"]["calendar_basis"]["calendar_revision_id"],
            new_revision_id,
        )
        deterministic = {
            row["date"]: row
            for row in affected["draft"]["content"]["deterministic"]
        }
        self.assertEqual(deterministic["2027-01-04"]["day_state"], "teaching")
        self.assertEqual(deterministic["2027-01-04"]["source_state"], "no_plan")
        self.assertEqual(deterministic["2027-01-06"]["day_state"], "rest")
        self.assertEqual(affected["plan"]["current_confirmed_version"], 1)

        # The appended draft can build its own confirmation target while the
        # old immutable confirmation remains current until the teacher decides.
        status, repaired_target = client.post(
            f"/api/weekly-plans/{affected_plan}/confirmation-preview",
            {"expected_draft_version": 3},
        )
        self.assertEqual(status, 200, repaired_target)
        self.assertEqual(repaired_target["target"]["draft_version"], 3)

        status, stable = client.get(f"/api/weekly-plans/{stable_plan}")
        self.assertEqual(status, 200, stable)
        self.assertEqual(stable["draft"]["version"], 2)
        self.assertEqual(stable["draft"]["content"]["theme"], "不受影响")
        self.assertEqual(
            stable["draft"]["content"]["calendar_basis"]["calendar_revision_id"],
            old_revision_id,
        )

        # The old save receipt remains readable and points at the old draft.
        status, receipt = client.get(
            f"/api/weekly-plans/operations/{save_request}"
        )
        self.assertEqual(status, 200, receipt)
        self.assertEqual(receipt["draft"]["version"], 2)
        self.assertEqual(receipt["draft"]["content"]["theme"], "修复前主题")

        status, plan = client.post(
            "/api/daily-plans", {"plan_date": "2027-01-04"}
        )
        self.assertEqual(status, 201, plan)
        for day, code in (
            ("2027-01-01", "DATE_NOT_ELIGIBLE"),
            ("2027-01-06", "DATE_NOT_ELIGIBLE"),
        ):
            with self.subTest(day=day):
                status, refused = client.post(
                    "/api/daily-plans", {"plan_date": day}
                )
                self.assertEqual(status, 422, refused)
                self.assertEqual(refused["error"]["code"], code)

        status, saved = client.patch(
            f"/api/weekly-plans/{affected_plan}",
            {
                "request_id": str(uuid.uuid4()),
                "expected_draft_version": 3,
                "patch": {"theme": "修复后主题"},
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["draft"]["version"], 4)
        self.assertEqual(saved["draft"]["content"]["theme"], "修复后主题")

        # The repaired database validates as a full backup and as an
        # incremental delta from the pre-repair database.
        post_repair_full = full_backup(reopened, "post-repair.kgmbackup")
        delta = self.tmp_root / "repair-delta.kgmbackup"
        service = backup_snapshot.SnapshotService(
            reopened,
            app_version="2027-repair-test",
            source_identity={"commit": "test", "tree": "repair"},
        )
        incremental = backup_incremental.create_incremental(
            service,
            pre_repair_full,
            post_repair_full,
            delta,
            parent_name=pre_repair_full.name,
            password=None,
            cancel=threading.Event(),
        )
        rebuilt = self.tmp_root / "repair-rebuilt.kgmbackup"
        backup_incremental.materialize_incremental(
            service,
            pre_repair_full,
            delta,
            rebuilt,
            password=None,
            cancel=threading.Event(),
        )
        verified = service.verify(
            rebuilt, password=None, cancel=threading.Event()
        )
        self.assertEqual(
            backup_incremental._identity(verified.manifest),
            incremental["current_identity"],
        )

        copy = self.tmp_root / "repaired-copy.db"
        source = sqlite3.connect(str(reopened.db_path))
        target = sqlite3.connect(str(copy))
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        facts = backup_validate.validate_database(
            copy,
            migrate_old=False,
            require_current=True,
            scratch_dir=self.tmp_root,
        )
        self.assertEqual(facts["revision"], head_revision())

        # A second read-only reopen appends nothing and leaves every row intact.
        before_reopen_calendar = query_rows(
            reopened.db_path,
            "SELECT * FROM local_calendar_days ORDER BY revision_id, date",
        )
        before_reopen_contents = query_rows(
            reopened.db_path,
            "SELECT * FROM local_weekly_plan_contents ORDER BY weekly_plan_id, version",
        )
        before_reopen_confirmations = query_rows(
            reopened.db_path,
            "SELECT * FROM local_weekly_plan_confirmations ORDER BY weekly_plan_id, version",
        )
        before_reopen_operations = query_rows(
            reopened.db_path,
            "SELECT * FROM local_weekly_plan_operations ORDER BY id",
        )
        server.stop()
        reopened.dispose()
        reopened_again = self.make_runtime()
        self.assertIsNone(reopened_again.calendar_repair_error)
        self.assertEqual(
            before_reopen_calendar,
            query_rows(
                reopened_again.db_path,
                "SELECT * FROM local_calendar_days ORDER BY revision_id, date",
            ),
        )
        self.assertEqual(
            before_reopen_contents,
            query_rows(
                reopened_again.db_path,
                "SELECT * FROM local_weekly_plan_contents "
                "ORDER BY weekly_plan_id, version",
            ),
        )
        self.assertEqual(
            before_reopen_confirmations,
            query_rows(
                reopened_again.db_path,
                "SELECT * FROM local_weekly_plan_confirmations "
                "ORDER BY weekly_plan_id, version",
            ),
        )
        self.assertEqual(
            before_reopen_operations,
            query_rows(
                reopened_again.db_path,
                "SELECT * FROM local_weekly_plan_operations ORDER BY id",
            ),
        )
        result = calendar_repair.repair_current_calendars(reopened_again)
        self.assertEqual(result.revisions, 0)
        self.assertEqual(result.days, 0)
        self.assertEqual(result.drafts, 0)

        server = self.start_server(reopened_again)
        client = server.client()
        status, saved = client.patch(
            f"/api/weekly-plans/{affected_plan}",
            {
                "request_id": str(uuid.uuid4()),
                "expected_draft_version": 4,
                "patch": {"theme": "重开后可编辑"},
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["draft"]["version"], 5)
        self.assertEqual(saved["draft"]["content"]["theme"], "重开后可编辑")

    def test_registered_fixture_unknown_year_is_not_backfilled(self):
        provider = StaticCalendarProvider(
            version="fixture-unknown-2027", unknown_years={2027}
        )
        cal.register_provider(provider, provider.version)
        self.addCleanup(cal.reset_provider)
        server = self.start_server()
        client = server.client()
        status, context = client.post(
            "/api/local/initialize",
            {
                "request_id": str(uuid.uuid4()),
                "display_name": "合成教师",
                "class_name": "中一班",
                "grade": "middle",
                "term_name": "跨年学期",
                "start_date": "2026-12-28",
                "end_date": "2027-01-10",
                "school_name": "合成幼儿园",
            },
        )
        self.assertEqual(status, 201, context)
        revision_id = context["terms"][0]["current_calendar_revision_id"]

        server.stop()
        server.runtime.dispose()
        cal.reset_provider()

        reopened = self.make_runtime()
        self.assertIsNone(reopened.calendar_repair_error)
        rows = {
            row["date"]: row
            for row in query_rows(
                reopened.db_path,
                "SELECT date, base_state, base_library_version "
                "FROM local_calendar_days WHERE revision_id = ? "
                "AND date BETWEEN '2027-01-01' AND '2027-01-10'",
                (revision_id,),
            )
        }
        for row in rows.values():
            self.assertEqual(row["base_state"], "unknown")
            self.assertEqual(row["base_library_version"], provider.version)

        server = self.start_server(reopened)
        client = server.client()
        status, refused = client.post(
            "/api/daily-plans", {"plan_date": "2027-01-04"}
        )
        self.assertEqual(status, 422, refused)
        self.assertEqual(refused["error"]["code"], "YEAR_NOT_COVERED")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
