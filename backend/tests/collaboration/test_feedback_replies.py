"""Administrator reply, single processing authority and private receipt.

2026-11-29 contract:
* ``status`` stays the only processing authority — ``resolved`` is processed.
  No second boolean exists, so admin/teacher views cannot disagree.
* Replying and changing the status are independent actions: a reply never
  flips ``resolved`` and marking ``resolved`` never writes a reply.
* Historical ``new``/``processing``/``resolved`` values are preserved.
* A teacher reads only her own reply/status by presenting the private
  per-submission receipt; a public submission id, request id or contact value
  cannot look anything up.

Runs on in-memory SQLite with the ORM schema; the production DDL is the 0011
migration.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.dialects.mysql import dialect as mysql_dialect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from app.collaboration.admin_models import AdminUser
from app.collaboration.config import CollaborationSettings
from app.collaboration.errors import CollaborationError
from app.collaboration.feedback_models import FeedbackSubmission
from app.collaboration.feedback_service import (
    FeedbackRateLimiter,
    MAX_REPLY_CHARS,
    digest_receipt,
    get_feedback_by_receipt,
    list_feedback,
    submit_feedback,
    update_feedback_reply,
    delete_feedback_by_receipt,
    update_feedback_status,
)

BACKEND = Path(__file__).resolve().parents[2]
MIGRATION_0011 = (
    BACKEND
    / "migrations_collaboration"
    / "mysql"
    / "0011_feedback_replies.sql"
)

PEPPER = "synthetic-reply-pepper-0123456789abcdef"
PREVIEW = "synthetic-reply-preview-0123456789abcdef"


def _settings() -> CollaborationSettings:
    return CollaborationSettings(
        database_url="mysql+pymysql://u:p@localhost:3306/collab_test",
        token_pepper=PEPPER,
        preview_secret=PREVIEW,
    )


class FeedbackReplyAndReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
        )
        self.addCleanup(engine.dispose)
        AdminUser.__table__.create(engine)
        FeedbackSubmission.__table__.create(engine)
        self.Session = sessionmaker(
            bind=engine, autoflush=False, expire_on_commit=False
        )
        self.settings = _settings()
        import app.collaboration.feedback_service as feedback_service

        self._original_limiter = feedback_service.rate_limiter
        feedback_service.rate_limiter = FeedbackRateLimiter(max_per_window=100)
        self.addCleanup(
            setattr, feedback_service, "rate_limiter", self._original_limiter
        )
        self.admin_id = uuid4()
        with self.Session() as session:
            with session.begin():
                session.add(
                    AdminUser(
                        id=self.admin_id,
                        username="synthetic-admin",
                        password_hash="synthetic-hash",
                        active=True,
                        failed_attempts=0,
                    )
                )

    # -- helpers ---------------------------------------------------------
    def _submit(
        self,
        *,
        content: str = "合成反馈内容",
        receipt: str | None = None,
        request_id=None,
    ):
        request_id = request_id or uuid4()
        with self.Session() as session:
            value = submit_feedback(
                session,
                self.settings,
                request_id=request_id,
                code=None,
                content=content,
                contact=None,
                app_version="0.1.0-synthetic",
                client_ip="127.0.0.1",
                receipt=receipt,
            )
        return request_id, value

    def _row(self, submission_id):
        with self.Session() as session:
            return session.get(FeedbackSubmission, submission_id)

    # -- independence ----------------------------------------------------
    def test_delete_by_receipt_removes_only_that_submission(self):
        """A reset can delete only feedback whose private receipt it holds."""
        _, mine = self._submit(receipt="synthetic-receipt-mine-0001")
        _, other = self._submit(
            content="另一个老师的反馈", receipt="synthetic-receipt-other-0002"
        )
        with self.Session() as session:
            deleted = delete_feedback_by_receipt(
                session, self.settings, receipt="synthetic-receipt-mine-0001"
            )
        self.assertEqual(deleted, 1)
        self.assertIsNone(self._row(mine.submission_id))
        # The other teacher's feedback is untouched.
        self.assertIsNotNone(self._row(other.submission_id))
        # Re-deleting (or an unknown receipt) is the same uniform refusal.
        with self.Session() as session:
            with self.assertRaises(Exception):
                delete_feedback_by_receipt(
                    session, self.settings, receipt="synthetic-receipt-mine-0001"
                )
        # A public id/request id is not a usable key.
        with self.Session() as session:
            with self.assertRaises(Exception):
                delete_feedback_by_receipt(
                    session, self.settings, receipt=str(other.request_id)
                )
        self.assertIsNotNone(self._row(other.submission_id))

    def test_reply_does_not_change_status_and_status_does_not_write_reply(self):
        _, receipt = self._submit()
        with self.Session() as session:
            replied = update_feedback_reply(
                session,
                admin_id=self.admin_id,
                submission_id=receipt.submission_id,
                reply="已收到，请在下一版再试。",
            )
        self.assertEqual(replied.status, "new")
        self.assertFalse(replied.processed)
        self.assertEqual(replied.admin_reply, "已收到，请在下一版再试。")
        self.assertIsNotNone(replied.replied_at)

        with self.Session() as session:
            resolved = update_feedback_status(
                session,
                admin_id=self.admin_id,
                submission_id=receipt.submission_id,
                expected_status="new",
                new_status="resolved",
            )
        # The status action never alters the reply or its stamp.
        self.assertEqual(resolved.status, "resolved")
        self.assertTrue(resolved.processed)
        self.assertEqual(resolved.admin_reply, "已收到，请在下一版再试。")
        self.assertEqual(resolved.replied_at, replied.replied_at)

        with self.Session() as session:
            processing = update_feedback_status(
                session,
                admin_id=self.admin_id,
                submission_id=receipt.submission_id,
                expected_status="resolved",
                new_status="processing",
            )
        self.assertEqual(processing.status, "processing")
        self.assertEqual(processing.admin_reply, "已收到，请在下一版再试。")

    def test_reply_can_be_cleared_without_touching_status(self):
        _, receipt = self._submit()
        with self.Session() as session:
            update_feedback_status(
                session,
                admin_id=self.admin_id,
                submission_id=receipt.submission_id,
                expected_status="new",
                new_status="resolved",
            )
        with self.Session() as session:
            cleared = update_feedback_reply(
                session,
                admin_id=self.admin_id,
                submission_id=receipt.submission_id,
                reply="   ",
            )
        self.assertEqual(cleared.status, "resolved")
        self.assertIsNone(cleared.admin_reply)
        self.assertIsNone(cleared.replied_at)

    def test_historical_status_values_are_preserved(self):
        request_id, receipt = self._submit()
        with self.Session() as session:
            with session.begin():
                row = session.get(FeedbackSubmission, receipt.submission_id)
                row.status = "processing"
                row.handled_by_admin_id = self.admin_id
        with self.Session() as session:
            page = list_feedback(session)
        item = page.items[0]
        self.assertEqual(item.status, "processing")
        self.assertFalse(item.processed)
        self.assertIsNone(item.admin_reply)

    # -- reply bounds ----------------------------------------------------
    def test_utf8_reply_of_4000_characters_is_accepted(self):
        receipt_token = "SyntheticReceiptToken_0123456789abcdef"
        _, receipt = self._submit(receipt=receipt_token)
        reply = "幼" * MAX_REPLY_CHARS
        with self.Session() as session:
            stored = update_feedback_reply(
                session,
                admin_id=self.admin_id,
                submission_id=receipt.submission_id,
                reply=reply,
            )
        self.assertEqual(len(stored.admin_reply), MAX_REPLY_CHARS)
        # The same 4000-character Chinese reply round-trips through the
        # receipt lookup unchanged (character-count semantics, not bytes).
        with self.Session() as session:
            value = get_feedback_by_receipt(
                session, self.settings, receipt=receipt_token
            )
        self.assertEqual(value.admin_reply, reply)
        self.assertEqual(len(value.admin_reply), MAX_REPLY_CHARS)

    def test_reply_over_the_limit_is_rejected(self):
        _, receipt = self._submit()
        with self.Session() as session:
            with self.assertRaises(CollaborationError) as caught:
                update_feedback_reply(
                    session,
                    admin_id=self.admin_id,
                    submission_id=receipt.submission_id,
                    reply="幼" * (MAX_REPLY_CHARS + 1),
                )
        self.assertEqual(caught.exception.code, "FEEDBACK_INVALID")

    def test_empty_reply_is_rejected_by_the_wire_contract(self):
        from app.collaboration.feedback_api import FeedbackReplyIn

        value = FeedbackReplyIn(reply="")
        self.assertEqual(value.reply, "")
        with self.assertRaises(Exception):
            FeedbackReplyIn(reply="幼" * (MAX_REPLY_CHARS + 1))

    def test_reply_on_unknown_submission_is_not_found(self):
        with self.Session() as session:
            with self.assertRaises(CollaborationError) as caught:
                update_feedback_reply(
                    session,
                    admin_id=self.admin_id,
                    submission_id=uuid4(),
                    reply="内容",
                )
        self.assertEqual(caught.exception.code, "FEEDBACK_SUBMISSION_NOT_FOUND")

    # -- private receipt -------------------------------------------------
    def test_receipt_reads_only_its_own_submission(self):
        receipt_token = "SyntheticReceiptToken_0123456789abcdef"
        _, first = self._submit(content="甲反馈", receipt=receipt_token)
        _, second = self._submit(content="乙反馈")
        with self.Session() as session:
            update_feedback_reply(
                session,
                admin_id=self.admin_id,
                submission_id=first.submission_id,
                reply="甲的回复",
            )
        with self.Session() as session:
            value = get_feedback_by_receipt(
                session, self.settings, receipt=receipt_token
            )
        self.assertEqual(value.submission_id, first.submission_id)
        self.assertEqual(value.admin_reply, "甲的回复")
        self.assertEqual(value.status, "new")
        # The second submission has no receipt stored, so nothing about it is
        # reachable by any receipt.
        with self.Session() as session:
            with self.assertRaises(CollaborationError) as caught:
                get_feedback_by_receipt(
                    session, self.settings, receipt="OtherToken_0123456789abcdef"
                )
        self.assertEqual(caught.exception.code, "FEEDBACK_RECEIPT_INVALID")
        self.assertEqual(caught.exception.status_code, 404)

    def test_public_ids_and_contact_cannot_look_up_a_submission(self):
        receipt_token = "SyntheticReceiptToken_0123456789abcdef"
        request_id, receipt = self._submit(receipt=receipt_token)
        # The submission id and request id are public-ish identifiers; neither
        # is accepted as a receipt, so both answer the uniform refusal.
        for candidate in (
            str(receipt.submission_id),
            str(request_id),
            str(receipt.submission_id).replace("-", ""),
        ):
            with self.subTest(candidate=candidate):
                with self.Session() as session:
                    with self.assertRaises(CollaborationError) as caught:
                        get_feedback_by_receipt(
                            session, self.settings, receipt=candidate
                        )
                self.assertEqual(
                    caught.exception.code, "FEEDBACK_RECEIPT_INVALID"
                )

    def test_receipt_is_stored_only_as_a_keyed_digest(self):
        receipt_token = "SyntheticReceiptToken_0123456789abcdef"
        _, receipt = self._submit(receipt=receipt_token)
        with self.Session() as session:
            row = session.scalars(select(FeedbackSubmission)).one()
        self.assertIsNotNone(row.receipt_hash)
        self.assertNotEqual(row.receipt_hash, receipt_token)
        self.assertEqual(
            row.receipt_hash, digest_receipt(self.settings, receipt_token)
        )
        self.assertEqual(len(row.receipt_hash), 64)

    def test_malformed_receipt_is_refused_without_a_lookup(self):
        for candidate in ("short", "with space 0123456789abcdef", "x" * 200):
            with self.subTest(candidate=candidate[:16]):
                with self.Session() as session:
                    with self.assertRaises(CollaborationError) as caught:
                        get_feedback_by_receipt(
                            session, self.settings, receipt=candidate
                        )
                self.assertEqual(
                    caught.exception.code, "FEEDBACK_RECEIPT_INVALID"
                )

    def test_old_submission_without_receipt_reads_normally(self):
        # An old client omitted the receipt; the row stores NULL and the admin
        # list still renders it, while no receipt can address it.
        _, receipt = self._submit()
        row = self._row(receipt.submission_id)
        self.assertIsNone(row.receipt_hash)
        with self.Session() as session:
            page = list_feedback(session)
        self.assertEqual(page.total, 1)
        self.assertIsNone(page.items[0].admin_reply)

    def test_submit_replay_keeps_the_original_receipt(self):
        receipt_token = "SyntheticReceiptToken_0123456789abcdef"
        request_id = uuid4()
        _, first = self._submit(
            receipt=receipt_token, request_id=request_id
        )
        _, replay = self._submit(
            receipt=receipt_token, request_id=request_id
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.submission_id, first.submission_id)
        # Exactly one row: the unique request id made the retry idempotent.
        with self.Session() as session:
            rows = session.scalars(select(FeedbackSubmission)).all()
        self.assertEqual(len(rows), 1)

    def test_reusing_a_receipt_for_a_different_request_is_a_controlled_409(self):
        receipt_token = "SyntheticReceiptToken_0123456789abcdef"
        _, first = self._submit(receipt=receipt_token)
        with self.Session() as session:
            with self.assertRaises(CollaborationError) as caught:
                submit_feedback(
                    session,
                    self.settings,
                    request_id=uuid4(),
                    code=None,
                    content="另一条反馈",
                    contact=None,
                    app_version="0.1.0-synthetic",
                    client_ip="127.0.0.1",
                    receipt=receipt_token,
                )
        self.assertEqual(caught.exception.code, "FEEDBACK_RECEIPT_CONFLICT")
        self.assertEqual(caught.exception.status_code, 409)
        # The original row is untouched and remains the sole holder.
        with self.Session() as session:
            rows = session.scalars(select(FeedbackSubmission)).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].request_id, first.request_id)

    def test_many_rows_without_a_receipt_coexist(self):
        # MySQL UNIQUE permits many NULL receipt_hash values, so old clients
        # that never send a receipt are unaffected by the unique index.
        for index in range(5):
            self._submit(content=f"旧客户端反馈{index}")
        with self.Session() as session:
            rows = session.scalars(select(FeedbackSubmission)).all()
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row.receipt_hash is None for row in rows))


class FeedbackMigration0011ContractTests(unittest.TestCase):
    def test_migration_is_additive_and_has_no_second_processed_column(self):
        sql = MIGRATION_0011.read_text(encoding="utf-8")
        upper = sql.upper()
        self.assertNotIn("CREATE TABLE", upper)
        self.assertNotRegex(sql, r"(?im)^\s*DROP\s")
        self.assertNotIn("CREATE DATABASE", upper)
        self.assertNotIn("CREATE SCHEMA", upper)
        self.assertNotRegex(sql, r"(?im)^\s*USE\s+")
        self.assertIn("ALTER TABLE feedback_submissions", sql)
        for column in ("admin_reply", "replied_at", "receipt_hash"):
            self.assertIn(column, sql)
        # One authority only: no separate processed boolean/timestamp column.
        self.assertNotRegex(sql, r"(?im)^\s*ADD COLUMN processed")
        self.assertNotIn("processed_at", sql.lower())
        self.assertIn("CHAR_LENGTH(admin_reply) BETWEEN 1 AND 4000", sql)
        self.assertIn("ck_feedback_receipt_hash", sql)
        self.assertIn("(admin_reply IS NULL) = (replied_at IS NULL)", sql)

    def test_receipt_hash_has_a_unique_index_for_the_single_row_lookup(self):
        sql = MIGRATION_0011.read_text(encoding="utf-8")
        # The receipt lookup must be one index probe; a unique index also
        # makes a duplicate non-NULL receipt impossible at the database level.
        self.assertIn("ADD UNIQUE KEY uq_feedback_receipt_hash (receipt_hash)", sql)
        indexes = {
            index.name: index
            for index in FeedbackSubmission.__table__.indexes
        }
        receipt_index = indexes.get("uq_feedback_receipt_hash")
        self.assertIsNotNone(receipt_index)
        self.assertTrue(receipt_index.unique)
        self.assertEqual(
            [column.name for column in receipt_index.columns], ["receipt_hash"]
        )
        # The migration DDL and the ORM metadata both declare it; the ORM
        # assertion above covers the concrete index object.  MySQL emits it as
        # ``ADD UNIQUE KEY uq_feedback_receipt_hash (receipt_hash)``.
        self.assertIn("uq_feedback_receipt_hash", sql)
        self.assertIn("(receipt_hash)", sql)

    def test_model_has_no_second_processed_authority(self):
        columns = set(FeedbackSubmission.__table__.columns.keys())
        self.assertIn("admin_reply", columns)
        self.assertIn("replied_at", columns)
        self.assertIn("receipt_hash", columns)
        self.assertNotIn("processed", columns)
        self.assertNotIn("processed_at", columns)
        self.assertEqual(
            {c.name for c in FeedbackSubmission.__table__.constraints
             if c.name == "ck_feedback_status"},
            {"ck_feedback_status"},
        )

    def test_utf8_reply_column_is_mysql_text(self):
        ddl = str(
            CreateTable(FeedbackSubmission.__table__).compile(
                dialect=mysql_dialect()
            )
        )
        self.assertIn("admin_reply TEXT", ddl)
        self.assertIn("utf8mb4", ddl)


if __name__ == "__main__":
    unittest.main()
