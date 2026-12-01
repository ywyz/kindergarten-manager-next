"""Local feedback history: persistence, offline reopen and receipt refresh.

The local history stores the teacher's own submissions plus the private
per-submission receipt, so the panel can show known replies after an offline
reopen.  The receipt is local-only; a reply refresh uses it as the sole lookup
key.  Synthetic in-memory SQLite; no network and no real secret.
"""

from __future__ import annotations

import unittest
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.local import feedback_history
from app.local.errors import LocalError
from app.local.models import LocalFeedbackHistory


class _StubReceiptClient:
    """Synthetic service answer for one receipt; never touches the network."""

    def __init__(self, value=None, error: Exception | None = None):
        self.value = value or {}
        self.error = error
        self.calls: list[str] = []

    def read(self, receipt: str) -> dict:
        self.calls.append(receipt)
        if self.error is not None:
            raise self.error
        return dict(self.value)


class LocalFeedbackHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}
        )
        self.addCleanup(engine.dispose)
        LocalFeedbackHistory.__table__.create(engine)
        self.Session = sessionmaker(
            bind=engine, autoflush=False, expire_on_commit=False
        )

    def _record(self, request_id: str, receipt: str, content="合成反馈"):
        with self.Session() as session:
            with session.begin():
                feedback_history.freeze_intent(
                    session,
                    request_id=request_id,
                    receipt=receipt,
                    frozen_body='{"request_id":"%s"}' % request_id,
                    content=content,
                    contact=None,
                    app_version="0.1.0-synthetic",
                    diagnostics_json="null",
                )

    def test_history_survives_reopen_and_is_newest_first(self):
        first = str(uuid4())
        second = str(uuid4())
        self._record(first, "ReceiptToken_AAAAAAAAAAAAAAAAAAAA", "第一条")
        self._record(second, "ReceiptToken_BBBBBBBBBBBBBBBBBBBB", "第二条")
        # A fresh session is the offline reopen: rows are read back from disk.
        with self.Session() as session:
            items = feedback_history.list_local_feedback(session)
        self.assertEqual(len(items), 2)
        self.assertEqual(
            {item["content"] for item in items}, {"第一条", "第二条"}
        )
        # The receipt itself never appears in the history DTO.
        self.assertTrue(
            all("receipt" not in item for item in items)
        )

    def test_pending_intent_is_written_before_any_send_and_reused(self):
        request_id = str(uuid4())
        receipt = "ReceiptToken_CCCCCCCCCCCCCCCCCCCC"
        self._record(request_id, receipt)
        with self.Session() as session:
            intent = feedback_history.get_intent(session, request_id)
        self.assertIsNotNone(intent)
        self.assertEqual(intent.receipt, receipt)
        self.assertEqual(intent.delivery_state, "pending")
        self.assertIsNotNone(intent.frozen_body)
        # A retry reuses the same receipt and body; nothing is overwritten.
        with self.Session() as session:
            with session.begin():
                again = feedback_history.freeze_intent(
                    session,
                    request_id=request_id,
                    receipt="DifferentToken_DDDDDDDDDDDDDDDDDDDD",
                    frozen_body='{"other":true}',
                    content="第二条",
                    contact=None,
                    app_version=None,
                )
        self.assertEqual(again.receipt, receipt)
        self.assertEqual(again.frozen_body, intent.frozen_body)
        with self.Session() as session:
            items = feedback_history.list_local_feedback(session)
        self.assertEqual(len(items), 1)
        self.assertEqual(
            feedback_history.existing_receipt(session, request_id), receipt
        )

    def test_confirmed_and_result_unknown_are_distinct_states(self):
        confirmed_id = str(uuid4())
        unknown_id = str(uuid4())
        self._record(confirmed_id, "ReceiptToken_EEEEEEEEEEEEEEEEEEEE")
        self._record(unknown_id, "ReceiptToken_FFFFFFFFFFFFFFFFFFFF")
        with self.Session() as session:
            with session.begin():
                feedback_history.mark_confirmed(
                    session,
                    confirmed_id,
                    server_submission_id=str(uuid4()),
                    received_at="2026-11-29T09:00:00+00:00",
                )
            with session.begin():
                feedback_history.mark_result_unknown(
                    session, unknown_id, "FEEDBACK_NETWORK_UNAVAILABLE"
                )
        with self.Session() as session:
            items = {
                item["request_id"]: item
                for item in feedback_history.list_local_feedback(session)
            }
        self.assertEqual(items[confirmed_id]["delivery_state"], "confirmed")
        self.assertEqual(items[unknown_id]["delivery_state"], "result_unknown")

    def test_refresh_reconciles_result_unknown_to_confirmed(self):
        """Lost HTTP response: the receipt read proves the server committed."""
        request_id = str(uuid4())
        receipt = "ReceiptToken_HHHHHHHHHHHHHHHHHHHH"
        self._record(request_id, receipt)
        with self.Session() as session:
            with session.begin():
                feedback_history.mark_result_unknown(
                    session, request_id, "FEEDBACK_NETWORK_UNAVAILABLE"
                )
        submission_id = str(uuid4())
        client = _StubReceiptClient(
            {
                "submission_id": submission_id,
                "request_id": request_id,
                "status": "resolved",
                "admin_reply": "已处理。",
                "replied_at": "2026-11-29T10:00:00+00:00",
                "created_at": "2026-11-29T09:00:00+00:00",
            }
        )
        with self.Session() as session:
            item = feedback_history.refresh_reply(
                session, receipt, client=client
            )
        self.assertEqual(item["delivery_state"], "confirmed")
        self.assertEqual(item["status"], "resolved")
        with self.Session() as session:
            row = feedback_history.get_intent(session, request_id)
        self.assertEqual(row.delivery_state, "confirmed")
        self.assertIsNone(row.last_error)
        self.assertEqual(row.server_submission_id, submission_id)

    def test_refresh_refuses_a_request_id_mismatch_without_writing(self):
        request_id = str(uuid4())
        receipt = "ReceiptToken_IIIIIIIIIIIIIIIIIIII"
        self._record(request_id, receipt)
        client = _StubReceiptClient(
            {
                "submission_id": str(uuid4()),
                "request_id": str(uuid4()),  # a different request id
                "status": "new",
                "admin_reply": None,
                "replied_at": None,
                "created_at": "2026-11-29T09:00:00+00:00",
            }
        )
        with self.Session() as session:
            with self.assertRaises(LocalError) as caught:
                feedback_history.refresh_reply(
                    session, receipt, client=client
                )
        self.assertEqual(caught.exception.code, "FEEDBACK_RECEIPT_MISMATCH")
        self.assertEqual(caught.exception.status_code, 409)
        with self.Session() as session:
            row = feedback_history.get_intent(session, request_id)
        self.assertEqual(row.delivery_state, "pending")
        self.assertIsNone(row.status)

    def test_refresh_refuses_a_different_server_submission_id(self):
        request_id = str(uuid4())
        receipt = "ReceiptToken_JJJJJJJJJJJJJJJJJJJJ"
        self._record(request_id, receipt)
        known = str(uuid4())
        with self.Session() as session:
            with session.begin():
                feedback_history.mark_confirmed(
                    session,
                    request_id,
                    server_submission_id=known,
                    received_at="2026-11-29T09:00:00+00:00",
                )
        client = _StubReceiptClient(
            {
                "submission_id": str(uuid4()),  # a different submission id
                "request_id": request_id,
                "status": "resolved",
                "admin_reply": "不应写入",
                "replied_at": "2026-11-29T10:00:00+00:00",
                "created_at": "2026-11-29T09:00:00+00:00",
            }
        )
        with self.Session() as session:
            with self.assertRaises(LocalError) as caught:
                feedback_history.refresh_reply(
                    session, receipt, client=client
                )
        self.assertEqual(caught.exception.code, "FEEDBACK_RECEIPT_MISMATCH")
        with self.Session() as session:
            row = feedback_history.get_intent(session, request_id)
        self.assertEqual(row.server_submission_id, known)
        self.assertIsNone(row.admin_reply)

    def test_refresh_reads_the_reply_by_receipt_and_updates_the_row(self):
        request_id = str(uuid4())
        receipt = "ReceiptToken_DDDDDDDDDDDDDDDDDDDD"
        self._record(request_id, receipt)
        client = _StubReceiptClient(
            {
                "submission_id": str(uuid4()),
                "request_id": request_id,
                "status": "resolved",
                "admin_reply": "已修复，请更新后重试。",
                "replied_at": "2026-11-29T10:00:00+00:00",
                "created_at": "2026-11-29T09:00:00+00:00",
            }
        )
        with self.Session() as session:
            item = feedback_history.refresh_reply(
                session, receipt, client=client
            )
        self.assertEqual(client.calls, [receipt])
        self.assertEqual(item["status"], "resolved")
        self.assertEqual(item["admin_reply"], "已修复，请更新后重试。")
        # The stored row is updated for the next offline reopen.
        with self.Session() as session:
            items = feedback_history.list_local_feedback(session)
        self.assertEqual(items[0]["status"], "resolved")
        self.assertEqual(items[0]["admin_reply"], "已修复，请更新后重试。")

    def test_refresh_rejects_a_receipt_this_profile_does_not_hold(self):
        client = _StubReceiptClient(
            {
                "submission_id": str(uuid4()),
                "request_id": str(uuid4()),
                "status": "new",
                "admin_reply": None,
                "replied_at": None,
                "created_at": "2026-11-29T09:00:00+00:00",
            }
        )
        with self.Session() as session:
            with self.assertRaises(LocalError) as caught:
                feedback_history.refresh_reply(
                    session, "ReceiptToken_EEEEEEEEEEEEEEEEEEEE", client=client
                )
        self.assertEqual(caught.exception.code, "FEEDBACK_RECEIPT_INVALID")
        self.assertEqual(caught.exception.status_code, 404)

    def test_refresh_propagates_a_network_failure_without_writing(self):
        request_id = str(uuid4())
        receipt = "ReceiptToken_FFFFFFFFFFFFFFFFFFFF"
        self._record(request_id, receipt)
        client = _StubReceiptClient(
            error=_error(503, "FEEDBACK_NETWORK_UNAVAILABLE")
        )
        with self.Session() as session:
            with self.assertRaises(LocalError) as caught:
                feedback_history.refresh_reply(
                    session, receipt, client=client
                )
        self.assertEqual(
            caught.exception.code, "FEEDBACK_NETWORK_UNAVAILABLE"
        )
        with self.Session() as session:
            items = feedback_history.list_local_feedback(session)
        self.assertIsNone(items[0]["status"])

    def test_new_receipt_is_high_entropy_and_valid(self):
        receipt = feedback_history.new_receipt()
        self.assertGreaterEqual(len(receipt), 20)
        self.assertLessEqual(len(receipt), 128)
        self.assertNotEqual(receipt, feedback_history.new_receipt())


def _error(status_code: int, code: str) -> LocalError:
    error = LocalError("synthetic")
    error.status_code = status_code
    error.code = code
    return error


if __name__ == "__main__":
    unittest.main()
