"""Real local reset route and SQLite; only upstream HTTP is simulated."""
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier, Event
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from uuid import uuid4

from sqlalchemy import text

from app.local import collaboration_hint, collaboration_proxy as cp, reset_service
from app.local.errors import LocalError, LocalValidationError
from tests.local.support import LocalTestCase, StaticCalendarProvider, calendar_provider


def refusal(status, code):
    body = json.dumps({"error": {
        "code": code, "message": "PRIVATE", "details": {"current_version_no": 17}
    }}).encode()
    return HTTPError("https://127.0.0.1/", status, "PRIVATE", {}, io.BytesIO(body))


class CloseResetTests(LocalTestCase):
    def test_two_connections_reuse_one_committed_claim(self):
        runtime = self.make_runtime()
        self.initialize(self.start_server(runtime).client())
        original_begin = reset_service.begin_immediate
        remember = reset_service._remember_pending_reset
        for same_id in (True, False):
            with self.subTest(same_id=same_id):
                with runtime.session() as session:
                    session.execute(text("DELETE FROM local_reset_pending"))
                    session.commit()
                first_id = str(uuid4())
                second_id = first_id.upper() if same_id else str(uuid4())
                inserted = Event()
                contending = Event()
                release = Event()
                before_refusal = Barrier(2, timeout=10)
                connections = []

                def begin(session):
                    connection = session.connection().connection.driver_connection
                    connections.append(connection)
                    if len(connections) == 2:
                        contending.set()
                    original_begin(session)

                def hold_claim(*args, **kwargs):
                    remember(*args, **kwargs)
                    inserted.set()
                    if not release.wait(10):
                        raise AssertionError("claim was not released")

                def attempt(number):
                    seen = []

                    def online(original, proof):
                        with closing(sqlite3.connect(runtime.db_path)) as db:
                            row = db.execute(
                                "SELECT request_id, verify_token FROM local_reset_pending"
                            ).fetchone()
                        seen.append((original, proof, row == (original, proof)))
                        before_refusal.wait()
                        raise LocalError("synthetic refusal")

                    with runtime.session() as session:
                        with self.assertRaisesRegex(LocalValidationError, "synthetic refusal"):
                            reset_service.reset_teacher_data(
                                session, request_id=number, start_over_online=online
                            )
                    return seen

                with patch.object(reset_service, "begin_immediate", side_effect=begin), \
                        patch.object(reset_service, "_remember_pending_reset", side_effect=hold_claim) as claim, \
                        ThreadPoolExecutor(max_workers=2) as workers:
                    winner = workers.submit(attempt, first_id)
                    try:
                        self.assertTrue(inserted.wait(10))
                        contender = workers.submit(attempt, second_id)
                        self.assertTrue(contending.wait(10))
                    finally:
                        release.set()
                    first = winner.result(timeout=15)
                    second = contender.result(timeout=15)
                    self.assertEqual(claim.call_count, 1)
                self.assertIsNot(connections[0], connections[1])
                self.assertEqual(first[0][0], first_id)
                self.assertTrue(first[0][1] and first[0][2] and first == second)
                with closing(sqlite3.connect(runtime.db_path)) as db:
                    self.assertTrue(db.execute("SELECT request_id, verify_token FROM local_reset_pending")
                                    .fetchall() == [first[0][:2]])
                    self.assertEqual(db.execute("SELECT count(*) FROM local_profile").fetchone()[0], 1)

    def test_completion_reserves_original_and_final_confirmation_across_archives(self):
        runtime = self.make_runtime()
        client = self.start_server(runtime).client()
        self.initialize(client)
        original, final = str(uuid4()), str(uuid4())
        refused = Mock(side_effect=LocalError("synthetic refusal"))
        with runtime.session() as session, self.assertRaises(LocalValidationError):
            reset_service.reset_teacher_data(session, request_id=original, start_over_online=refused)
        accepted = Mock(return_value={"online_start_over": 1})
        with runtime.session() as session:
            reset_service.reset_teacher_data(session, request_id=final, start_over_online=accepted)
        self.assertTrue(accepted.call_args == refused.call_args)
        with closing(sqlite3.connect(runtime.db_path)) as db:
            self.assertEqual(db.execute("SELECT request_id FROM local_reset_receipts ORDER BY request_id")
                             .fetchall(), [(rid,) for rid in sorted((original, final))])
        self.initialize(client, display_name="另一合成档案")
        blocked = Mock()
        for rid in (original.upper(), final):
            with runtime.session() as session, self.assertRaisesRegex(LocalValidationError, "另一个档案"):
                reset_service.reset_teacher_data(session, request_id=rid, start_over_online=blocked)
        blocked.assert_not_called()
        self.assertEqual(client.get("/api/local/context")[0], 200)

    def test_pure_local_reset_without_pending_or_receipt_tables(self):
        runtime = self.make_runtime()
        self.initialize(self.start_server(runtime).client())
        with runtime.session() as session:
            session.execute(text("DROP TABLE local_reset_pending"))
            session.execute(text("DROP TABLE local_reset_receipts"))
            session.commit()
            result = reset_service.reset_teacher_data(session, request_id=str(uuid4()))
        self.assertEqual(result["cleared"]["local_profile"], 1)

    def test_generation_change_during_online_reset_stops_local_cleanup(self):
        runtime = self.make_runtime()
        self.initialize(self.start_server(runtime).client())
        original = str(uuid4())
        forget = Mock()
        blocked = Mock()
        with runtime.session() as session, self.assertRaisesRegex(LocalValidationError, "档案已变化"):
            reset_service.reset_teacher_data(
                session, profile_id=None, request_id=original, start_over_online=blocked
            )
        blocked.assert_not_called()

        def change_archive(_number, _proof):
            with runtime.session() as other:
                reset_service.begin_immediate(other)
                other.execute(text("UPDATE local_profile SET created_at = '2025-01-02 03:04:05'"))
                other.commit()
            return {"online_start_over": 1}

        with runtime.session() as session, self.assertRaisesRegex(LocalValidationError, "档案已变化"):
            reset_service.reset_teacher_data(
                session, request_id=original, start_over_online=change_archive,
                forget_credentials=forget,
            )
        forget.assert_not_called()
        with runtime.session() as session, self.assertRaisesRegex(LocalValidationError, "另一个档案"):
            reset_service.reset_teacher_data(
                session, request_id=original.upper(), start_over_online=blocked
            )
        blocked.assert_not_called()
        with closing(sqlite3.connect(runtime.db_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM local_profile").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT request_id FROM local_reset_pending").fetchone(),
                             (original,))
            self.assertIsNone(db.execute("SELECT 1 FROM local_reset_receipts").fetchone())

    def test_protection_stops_cleanup_and_reuses_pending_proof(self):
        self.enterContext(calendar_provider(StaticCalendarProvider()))
        runtime = self.make_runtime()
        server = self.start_server(runtime)
        client = server.client()
        self.initialize(client)
        status, _ = client.post("/api/daily-plans", {
            "plan_date": "2026-09-01", "raw_lesson_plan": "保留输入"
        })
        self.assertEqual(status, 201)
        proxy = cp.CollaborationProxy("https://127.0.0.1")
        server.app.state.collaboration_proxy = proxy
        forget = Mock(return_value={})
        server.app.state.forget_credentials = forget
        teacher = dict(teacher_id=str(uuid4()), school_id=str(uuid4()),
                       display_name="合成", school_name="合成园")
        with patch.object(proxy, "_send", return_value=teacher):
            status, _ = client.post("/api/local/collaboration/connect",
                                    {"credential": "synthetic"})
        self.assertEqual(status, 200)
        hint = collaboration_hint.read_hint(runtime.db_path)
        self.assertEqual(hint["teacher_id"], teacher["teacher_id"])
        first = str(uuid4())
        pending = None
        for expected, code in (
            (409, "GARDEN_LINKED"),
            (503, "GARDEN_PROTECTION_UNAVAILABLE"),
            (409, "GARDEN_GENERATION_MISMATCH"),
        ):
            with self.subTest(code=code), patch.object(
                cp._OPENER, "open", side_effect=refusal(expected, code)
            ) as send, patch.object(proxy, "read_start_over_receipt") as lookup:
                status, body = client.post("/api/local/reset-self", {
                    "confirm": True, "request_id": first if pending is None else str(uuid4())
                })
                self.assertEqual(status, expected)
                error = body["error"]
                self.assertEqual(error["code"], code)
                self.assertIn("本机数据未删除", error["message"])
                self.assertNotIn("重试", error["message"])
                self.assertNotIn("PRIVATE", str(body))
                self.assertFalse(error.get("details"))
                lookup.assert_not_called()
                forget.assert_not_called()
                self.assertTrue(proxy.status().connected)
                self.assertEqual(collaboration_hint.read_hint(runtime.db_path), hint)
                with closing(sqlite3.connect(runtime.db_path)) as db:
                    rows = db.execute(
                        "SELECT request_id, verify_token, generation_hash FROM local_reset_pending"
                    ).fetchall()
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0][0], first)
                    self.assertTrue(rows[0][1] and (pending is None or rows == pending))
                    pending = rows
                    self.assertEqual(db.execute("SELECT raw_lesson_plan FROM "
                                                "local_daily_plan_contents").fetchall(), [("保留输入",)])
                    self.assertEqual(db.execute("SELECT count(*) FROM local_profile").fetchone()[0], 1)
                    self.assertIsNone(db.execute("SELECT 1 FROM local_reset_receipts").fetchone())
                self.assertEqual(send.call_count, 1)
                headers = dict((k.lower(), v) for k, v in send.call_args.args[0].header_items())
                self.assertEqual(headers["x-kgm-start-over-request"], first)
                self.assertTrue(headers["x-kgm-start-over-verify"] == pending[0][1])

    def test_unexpected_failure_never_echoes_exception(self):
        server = self.start_server()
        client = server.client()
        self.initialize(client)
        server.app.state.start_over_online = Mock(side_effect=RuntimeError("PRIVATE"))
        status, body = client.post("/api/local/reset-self", {
            "confirm": True, "request_id": str(uuid4())
        })
        self.assertEqual(status, 422)
        self.assertEqual(body["error"]["code"], "VALIDATION_ERROR")
        self.assertNotIn("PRIVATE", str(body))
        self.assertIn("本机数据未删除", body["error"]["message"])

    def test_ordinary_outage_still_looks_up_original_proof(self):
        proxy = cp.CollaborationProxy("https://127.0.0.1")
        teacher = dict(teacher_id=str(uuid4()), school_id=str(uuid4()),
                       display_name="合成", school_name="合成园")
        with patch.object(proxy, "_send", return_value=teacher):
            proxy.connect("synthetic")
        number = str(uuid4())
        with patch.object(cp._OPENER, "open", side_effect=refusal(503, "OUTAGE")), \
                patch.object(proxy, "read_start_over_receipt", return_value={"request_id": number}) as lookup:
            result = proxy.start_over(number, "synthetic-proof")
        lookup.assert_called_once_with(number, "synthetic-proof")
        self.assertEqual(result["request_id"], number)
        self.assertFalse(proxy.status().connected)

    def test_only_exact_reset_pairs_are_special(self):
        proxy = cp.CollaborationProxy("https://127.0.0.1")
        for path, status, code, local in (
            ("/me", 409, "GARDEN_LINKED", "COLLABORATION_CONFLICT"),
            ("/me/start-over", 409, "GARDEN_PROTECTION_UNAVAILABLE", "COLLABORATION_CONFLICT"),
            ("/me/start-over", 503, "GARDEN_LINKED", "COLLABORATION_UPSTREAM_UNAVAILABLE"),
        ):
            with self.subTest(path=path, code=code), patch.object(
                cp._OPENER, "open", side_effect=refusal(status, code)
            ), self.assertRaises(LocalError) as caught:
                proxy._send(0, None, "GET" if path == "/me" else "POST", path, None)
            self.assertEqual(caught.exception.code, local)
            self.assertNotIn("PRIVATE", str(caught.exception))
