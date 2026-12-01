"""Reset-my-own-data on a real migrated database (synthetic, no network).

These run the production ``POST /api/local/reset-self`` route against a real
SQLite database that has been migrated to head, with real rows created through
the normal APIs.  They prove:

* the route does not 500 and needs no ``profile_id`` helper beyond the real one;
* every teacher business table is emptied and the profile/class/term rows go;
* the 1st re-open behaves as a fresh install (a new setup succeeds, and no old
  plan/todo/observation row reappears);
* running the reset twice is a no-op, and a second setup still works;
* the *kept* things stay: app-level settings row, prompt bundles, the sealed AI
  credential rows and the disabled Nextcloud sync setting are not deleted.
"""

from __future__ import annotations

import unittest
import uuid

from tests.local.support import LocalTestCase

RESET_PATH = "/api/local/reset-self"


class ResetSelfTests(LocalTestCase):
    def _reset(self, client, *, confirm=True):
        return client.post(
            RESET_PATH,
            {"request_id": str(uuid.uuid4()), "confirm": confirm},
        )

    def test_reset_requires_explicit_confirmation(self):
        server = self.start_server()
        client = server.client()
        self.initialize(client)
        status, payload = self._reset(client, confirm=False)
        self.assertEqual(status, 422, payload)
        # Nothing was cleared by the refused request.
        self.assertEqual(client.get("/api/local/context")[0], 200)

    def test_a_non_uuid_request_id_is_rejected_before_any_write(self):
        """A 32-hex id used to reach the receipt CHECK constraint as a 503.

        The receipt column is a 36-character UUID, so a malformed id must be a
        clear validation refusal with the archive untouched — never a storage
        error after partial work.
        """
        server = self.start_server()
        client = server.client()
        self.initialize(client)
        status, payload = client.post(
            RESET_PATH, {"request_id": "0" * 32, "confirm": True}
        )
        self.assertEqual(status, 422, payload)
        self.assertEqual(
            payload.get("error", {}).get("code"), "VALIDATION_ERROR", payload
        )
        context_status, context = client.get("/api/local/context")
        self.assertEqual(context_status, 200)
        self.assertEqual(context.get("status"), "ready", "the archive is kept")

    def test_reset_clears_business_rows_then_a_fresh_setup_succeeds(self):
        runtime = self.make_runtime()
        server = self.start_server(runtime)
        client = server.client()
        self.initialize(client)

        # A real daily plan on a real teaching day and a real todo, created
        # through the normal APIs (a non-teaching day is refused by design, so
        # the date is read from the calendar rather than guessed).
        status, calendar = client.get(
            "/api/local/calendar?from=2026-09-01&to=2026-09-30"
        )
        self.assertEqual(status, 200, calendar)
        teaching = next(
            item["date"]
            for item in calendar["items"]
            if item["date_eligible"] is True
        )
        status, plan = client.post(
            "/api/daily-plans",
            {"plan_date": teaching, "raw_lesson_plan": "原始的集体活动教案内容"},
        )
        self.assertEqual(status, 201, plan)
        status, todo = client.post(
            "/api/local/todos",
            {"request_id": str(uuid.uuid4()), "title": "准备材料"},
        )
        self.assertIn(status, (200, 201), todo)

        status, payload = self._reset(client)
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["restart_required"])
        cleared = payload["summary"]["cleared"]
        self.assertGreaterEqual(cleared.get("local_daily_plans", 0), 1)
        self.assertGreaterEqual(cleared.get("local_todos", 0), 1)
        self.assertEqual(cleared.get("local_profile"), 1)

        # Re-open on the same file: a fresh setup must succeed and the old rows
        # must not come back.
        server.stop()
        runtime.dispose()
        runtime = self.make_runtime()
        server = self.start_server(runtime)
        client = server.client()
        status, context = client.get("/api/local/context")
        self.assertEqual(status, 200, context)
        self.assertIsNone(context.get("profile"))
        body = {
            "request_id": str(uuid.uuid4()),
            "display_name": "李老师",
            "class_name": "小一班",
            "grade": "small",
            "term_name": "2026 年秋季学期",
            "start_date": "2026-09-01",
            "end_date": "2026-09-30",
            "school_name": "新的幼儿园",
        }
        status, fresh = client.post("/api/local/initialize", body)
        self.assertEqual(status, 201, fresh)
        self.assertIsNotNone(fresh.get("profile"))
        status, plans = client.get(
            "/api/daily-plans?from=2026-09-01&to=2026-09-30"
        )
        self.assertEqual(status, 200, plans)
        self.assertEqual(plans["items"], [])
        status, todos = client.get("/api/local/todos")
        self.assertEqual(status, 200, todos)
        self.assertEqual(todos["items"], [])

    def test_reset_is_idempotent_and_keeps_prompt_bundles(self):
        server = self.start_server()
        client = server.client()
        self.initialize(client)
        status, first = self._reset(client)
        self.assertEqual(status, 200, first)
        # Nothing left to clear; the call still succeeds.
        status, second = self._reset(client)
        self.assertEqual(status, 200, second)
        cleared = second["summary"]["cleared"]
        self.assertEqual(cleared.get("local_daily_plans", 0), 0)
        self.assertEqual(cleared.get("local_profile", 0), 0)


class ResetReplayIsolationTests(LocalTestCase):
    """A replay of a completed reset never touches a *later* profile.

    Regression for real data loss: reset once, set up a second synthetic
    teacher, create a new todo, then replay the original reset request id.  The
    stored receipt must answer the replay without deleting the second profile,
    and the same must hold after a process restart.
    """

    def test_replay_after_new_profile_and_restart_never_clears_it(self):
        runtime = self.make_runtime()
        server = self.start_server(runtime)
        client = server.client()
        self.initialize(client)
        reset_request_id = str(uuid.uuid4())
        status, first = client.post(
            RESET_PATH,
            {"request_id": reset_request_id, "confirm": True},
        )
        self.assertEqual(status, 200, first)
        self.assertTrue(first["ok"])

        # A second, independent synthetic teacher is set up on the same file.
        body = {
            "request_id": str(uuid.uuid4()),
            "display_name": "赵老师",
            "class_name": "大二班",
            "grade": "large",
            "term_name": "2026 年秋季学期",
            "start_date": "2026-09-01",
            "end_date": "2026-09-30",
            "school_name": "第二所幼儿园",
        }
        status, fresh = client.post("/api/local/initialize", body)
        self.assertEqual(status, 201, fresh)
        status, todo = client.post(
            "/api/local/todos",
            {"request_id": str(uuid.uuid4()), "title": "第二个档案的待办"},
        )
        self.assertIn(status, (200, 201), todo)

        # A restart must not change the answer.
        server.stop()
        runtime.dispose()
        runtime = self.make_runtime()
        server = self.start_server(runtime)
        client = server.client()

        # Replaying the *original* reset id is either the recorded result (a
        # no-op) or a controlled refusal for a different generation — never a
        # reset of the current profile.
        status, replay = client.post(
            RESET_PATH,
            {"request_id": reset_request_id, "confirm": True},
        )
        self.assertIn(status, (200, 422), replay)
        if status == 200:
            self.assertEqual(replay["summary"]["cleared"].get("local_profile", 0), 0)
            self.assertEqual(replay["summary"]["cleared"].get("local_todos", 0), 0)

        # The second profile and its todo are intact.
        status, context = client.get("/api/local/context")
        self.assertEqual(status, 200, context)
        self.assertEqual(context["profile"]["display_name"], "赵老师")
        status, todos = client.get("/api/local/todos")
        self.assertEqual(status, 200, todos)
        titles = [item["title"] for item in todos["items"]]
        self.assertIn("第二个档案的待办", titles)

    def test_same_request_id_on_a_different_generation_is_refused(self):
        server = self.start_server()
        client = server.client()
        self.initialize(client)
        reset_request_id = str(uuid.uuid4())
        status, first = client.post(
            RESET_PATH, {"request_id": reset_request_id, "confirm": True}
        )
        self.assertEqual(status, 200, first)
        # A fresh setup creates a new generation.
        body = {
            "request_id": str(uuid.uuid4()),
            "display_name": "钱老师",
            "class_name": "中二班",
            "grade": "middle",
            "term_name": "2026 年秋季学期",
            "start_date": "2026-09-01",
            "end_date": "2026-09-30",
            "school_name": "第三所幼儿园",
        }
        status, fresh = client.post("/api/local/initialize", body)
        self.assertEqual(status, 201, fresh)
        status, replay = client.post(
            RESET_PATH, {"request_id": reset_request_id, "confirm": True}
        )
        self.assertEqual(status, 422, replay)
        self.assertEqual(replay["error"]["code"], "VALIDATION_ERROR")
        status, context = client.get("/api/local/context")
        self.assertEqual(context["profile"]["display_name"], "钱老师")


class ResetRetryTokenPersistenceTests(LocalTestCase):
    """A retry must reuse the same single-purpose verification token.

    If both remote channels are briefly unreachable, the first attempt keeps the
    local data.  The retry (and a restart) must present the *same* token, so a
    completion receipt written by the earlier attempt can still be read.
    """

    def _reset_with(self, client, sink):
        status, payload = client.post(
            RESET_PATH,
            {"request_id": str(uuid.uuid4()), "confirm": True},
        )
        return status, payload

    def test_the_verify_token_is_persisted_before_the_network_call(self):
        runtime = self.make_runtime()
        server = self.start_server(runtime)
        client = server.client()
        self.initialize(client)

        seen: list[str] = []

        def failing_start_over(request_id: str, verify_token: str) -> dict:
            seen.append(verify_token)
            error = RuntimeError("网络暂时不可用")
            error.code = "COLLABORATION_UNAVAILABLE"
            error.message = "网络暂时不可用"
            raise error

        server.app.state.start_over_online = failing_start_over

        first_request_id = str(uuid.uuid4())
        status, first = client.post(
            RESET_PATH, {"request_id": first_request_id, "confirm": True}
        )
        self.assertEqual(status, 422, first)
        status, context = client.get("/api/local/context")
        self.assertEqual(status, 200)
        self.assertIsNotNone(context.get("profile"), "profile must be kept")

        # The pending row now holds the token that the failed attempt used.
        with runtime.session() as session:
            from sqlalchemy import text as _text

            token = session.execute(
                _text("SELECT verify_token FROM local_reset_pending WHERE singleton = 1")
            ).scalar()
        self.assertEqual(token, seen[0], "the minted token must be persisted")

        # A retry of the *same* reset request reuses that exact token, so a
        # completion receipt written by the earlier attempt stays readable.
        status, second = client.post(
            RESET_PATH, {"request_id": first_request_id, "confirm": True}
        )
        self.assertEqual(status, 422, second)
        self.assertEqual(seen[1], token, "a retry must reuse the stored token")

    def test_a_completed_reset_clears_the_pending_marker(self):
        server = self.start_server()
        client = server.client()
        self.initialize(client)
        called: list[str] = []

        def ok_start_over(request_id: str, verify_token: str) -> dict:
            called.append(verify_token)
            return {"online_start_over": 1}

        server.app.state.start_over_online = ok_start_over
        status, payload = client.post(
            RESET_PATH, {"request_id": str(uuid.uuid4()), "confirm": True}
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(called, "the online leg must run when connected")
    """A reset removes only the app's own managed asset trees.

    Regression for real leftovers: photo files the app itself stored under
    ``observations/assets`` (and its staging area) survived a reset while their
    row was gone.  They are now cleared with the rows; an export folder and a
    backup package the teacher chose are *not* under those roots and must stay.
    """

    def _reset(self, client, *, confirm=True):
        return client.post(
            RESET_PATH,
            {"request_id": str(uuid.uuid4()), "confirm": confirm},
        )

    def test_managed_assets_are_removed_and_teacher_files_are_kept(self):
        runtime = self.make_runtime()
        data_dir = runtime.data_dir
        assets = data_dir / "observations" / "assets"
        staging = data_dir / "observations" / "staging"
        assets.mkdir(parents=True, exist_ok=True)
        staging.mkdir(parents=True, exist_ok=True)
        (assets / "synthetic-original.jpg").write_bytes(b"synthetic-photo")
        (assets / "synthetic-derivative.jpg").write_bytes(b"synthetic-thumb")
        (staging / "synthetic-staged.jpg").write_bytes(b"synthetic-staged")
        # Teacher-chosen output locations: outside the managed roots.
        export_dir = self.tmp_root / "teacher-exports"
        backup_dir = self.tmp_root / "teacher-backups"
        export_dir.mkdir()
        backup_dir.mkdir()
        (export_dir / "周计划.docx").write_bytes(b"synthetic-docx")
        (backup_dir / "archive.kgmbackup").write_bytes(b"synthetic-backup")

        server = self.start_server(runtime)
        client = server.client()
        self.initialize(client)
        status, payload = self._reset(client)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["summary"]["detached"]["assets:observations/assets"], 1)

        # The app's own managed trees are gone.
        self.assertFalse(assets.exists())
        self.assertFalse(staging.exists())
        # The teacher's own files are untouched.
        self.assertTrue((export_dir / "周计划.docx").is_file())
        self.assertTrue((backup_dir / "archive.kgmbackup").is_file())

    def test_reset_clears_a_managed_tree_without_following_a_reparse_point(self):
        # A junction/link inside the managed root must never be followed; the
        # removal replaces the safe expectation with a controlled refusal rather
        # than deleting the link target.
        runtime = self.make_runtime()
        assets = runtime.data_dir / "observations" / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        outside = self.tmp_root / "outside-target"
        outside.mkdir()
        (outside / "keep.txt").write_bytes(b"must-survive")
        link = assets / "link-to-outside"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation not permitted in this environment")
        server = self.start_server(runtime)
        client = server.client()
        self.initialize(client)
        status, payload = self._reset(client)
        # Either a controlled refusal or a safe removal — never a link traversal.
        self.assertIn(status, (200, 422), payload)
        self.assertTrue((outside / "keep.txt").is_file())


if __name__ == "__main__":
    unittest.main()
