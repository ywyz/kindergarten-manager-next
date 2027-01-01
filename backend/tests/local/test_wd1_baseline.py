"""WD1 G2 batch 01 baseline regressions (backend side).

These tests use the real LocalRuntime SQLite file, real SQLAlchemy sessions,
the real feedback submission/history write helpers and an independent sqlite3
connection for visibility checks.  No external network is used.

On the current dev tree the R1 assertions are expected to fail (the old
feedback path uses ``with session.begin()`` without a real SQLite write
transaction).  They become the replayable red baseline for G2 batch 03.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.local import feedback as feedback_api
from app.local import feedback_history
from app.local.errors import LocalError
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate
from tests.local.wd1_fixtures import (
    ACTUAL_BATCH01_TESTS,
    EXPECTED_CASE_IDS,
    FIXED_R1_APP_VERSION,
    FIXED_R1_CONTENT,
    FIXED_R1_RECEIVED_AT,
    FIXED_R1_RECEIPT,
    FIXED_R1_REQUEST_ID,
    FIXED_R1_SERVER_SUBMISSION_ID,
    WD1_CASE_INDEX,
)


def _make_runtime(tmp_path):
    runtime = LocalRuntime(tmp_path / "data", credential_root=tmp_path / "cred")
    runtime.prepare()
    runtime.app_version = FIXED_R1_APP_VERSION
    return runtime


def _row_count(db_path):
    connection = sqlite3.connect(str(db_path))
    try:
        return int(
            connection.execute(
                "SELECT count(*) FROM local_feedback_history"
            ).fetchone()[0]
        )
    finally:
        connection.close()


def _fixed_body():
    return json.dumps(
        {
            "request_id": FIXED_R1_REQUEST_ID,
            "content": FIXED_R1_CONTENT,
            "contact": None,
            "app_version": FIXED_R1_APP_VERSION,
            "receipt": FIXED_R1_RECEIPT,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _submit_data():
    return feedback_api.FeedbackSubmitIn(
        request_id=UUID(FIXED_R1_REQUEST_ID),
        content=FIXED_R1_CONTENT,
        contact=None,
        feedback_code=None,
        diagnostics=None,
    )


class _RecordingClient:
    def __init__(self):
        self.calls = []

    def submit_json(self, body):
        self.calls.append(body)
        return {
            "submission_id": FIXED_R1_SERVER_SUBMISSION_ID,
            "request_id": FIXED_R1_REQUEST_ID,
            "received_at": FIXED_R1_RECEIVED_AT,
            "replayed": False,
        }


def test_r1_feedback_submit_freeze_failure_is_real_transaction_rollback(
    tmp_path, monkeypatch
):
    runtime = _make_runtime(tmp_path)
    try:
        monkeypatch.setattr(
            feedback_history, "new_receipt", lambda: FIXED_R1_RECEIPT
        )
        original_freeze = feedback_history.freeze_intent
        visible_after_flush = []

        def freeze_then_fail(session, **kwargs):
            original_freeze(session, **kwargs)
            # Independent connection: a real uncommitted transaction must
            # hide the INSERT; the old session.begin() path does not.
            visible_after_flush.append(_row_count(runtime.db_path))
            raise RuntimeError("WD1-R1 synthetic freeze failure after flush")

        monkeypatch.setattr(feedback_history, "freeze_intent", freeze_then_fail)
        client = _RecordingClient()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    runtime=runtime, feedback_ssl_context=None
                )
            )
        )
        with pytest.raises(LocalError) as caught:
            feedback_api.feedback_submit(
                _submit_data(), request, client=client
            )
        assert caught.value.code == "FEEDBACK_HISTORY_UNAVAILABLE"
        assert visible_after_flush == [0], visible_after_flush
        assert _row_count(runtime.db_path) == 0
        assert client.calls == []
        print(
            "WD1_EVIDENCE "
            + json.dumps(
                {
                    "test": "r1_freeze_failure",
                    "visible_after_flush": visible_after_flush,
                    "rows_after_rollback": _row_count(runtime.db_path),
                    "sent": len(client.calls),
                },
                ensure_ascii=False,
            )
        )
    finally:
        runtime.dispose()


def test_r1_late_unknown_cannot_downgrade_confirmed_feedback(tmp_path):
    runtime = _make_runtime(tmp_path)
    try:
        session = runtime.session()
        try:
            begin_immediate(session)
            feedback_history.freeze_intent(
                session,
                request_id=FIXED_R1_REQUEST_ID,
                receipt=FIXED_R1_RECEIPT,
                frozen_body=_fixed_body(),
                content=FIXED_R1_CONTENT,
                contact=None,
                app_version=FIXED_R1_APP_VERSION,
                diagnostics_json="null",
            )
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

        session = runtime.session()
        try:
            begin_immediate(session)
            feedback_history.mark_confirmed(
                session,
                FIXED_R1_REQUEST_ID,
                server_submission_id=FIXED_R1_SERVER_SUBMISSION_ID,
                received_at=FIXED_R1_RECEIVED_AT,
            )
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

        session = runtime.session()
        try:
            begin_immediate(session)
            feedback_history.mark_result_unknown(
                session,
                FIXED_R1_REQUEST_ID,
                "FEEDBACK_NETWORK_UNAVAILABLE",
            )
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

        session = runtime.session()
        try:
            row = feedback_history.get_intent(session, FIXED_R1_REQUEST_ID)
            assert row.delivery_state == "confirmed"
            assert row.server_submission_id == FIXED_R1_SERVER_SUBMISSION_ID
            assert row.last_error is None
            print(
                "WD1_EVIDENCE "
                + json.dumps(
                    {
                        "test": "r1_late_unknown_after_confirmed",
                        "delivery_state": row.delivery_state,
                        "last_error": row.last_error,
                    },
                    ensure_ascii=False,
                )
            )
        finally:
            session.close()
    finally:
        runtime.dispose()


def test_r1_legacy_null_frozen_body_is_not_replayed_or_replaced(
    tmp_path, monkeypatch
):
    runtime = _make_runtime(tmp_path)
    try:
        session = runtime.session()
        try:
            begin_immediate(session)
            original = feedback_history.freeze_intent(
                session,
                request_id=FIXED_R1_REQUEST_ID,
                receipt=FIXED_R1_RECEIPT,
                frozen_body=None,
                content=FIXED_R1_CONTENT,
                contact=None,
                app_version=FIXED_R1_APP_VERSION,
                diagnostics_json="null",
            )
            original_id = original.id
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

        monkeypatch.setattr(
            feedback_history, "new_receipt", lambda: "WD1_NEW_RECEIPT_MUST_NOT_REPLACE"
        )
        client = _RecordingClient()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    runtime=runtime, feedback_ssl_context=None
                )
            )
        )
        try:
            feedback_api.feedback_submit(
                _submit_data(), request, client=client
            )
        except LocalError:
            pass

        session = runtime.session()
        try:
            row = feedback_history.get_intent(session, FIXED_R1_REQUEST_ID)
            assert row.id == original_id
            assert row.receipt == FIXED_R1_RECEIPT
            assert row.frozen_body is None
        finally:
            session.close()
        assert client.calls == []
        print(
            "WD1_EVIDENCE "
            + json.dumps(
                {
                    "test": "r1_legacy_null_body",
                    "row_receipt": row.receipt,
                    "row_frozen_body_is_null": row.frozen_body is None,
                    "sent": len(client.calls),
                },
                ensure_ascii=False,
            )
        )
    finally:
        runtime.dispose()


def test_wd1_case_index_covers_all_t_k_v_cases():
    assert set(WD1_CASE_INDEX) == set(EXPECTED_CASE_IDS)
    assert len(WD1_CASE_INDEX) == 20
    for case_id, entry in WD1_CASE_INDEX.items():
        assert entry.case_id == case_id
        assert entry.area and entry.acceptance and entry.planned_batch
        assert entry.focus
        assert set(entry.baseline_tests) <= ACTUAL_BATCH01_TESTS
        assert ("待核" if not entry.baseline_tests else "已建基线") == (
            entry.baseline_status
        )
    for version_case in ("V01", "V02", "V03", "V04"):
        assert WD1_CASE_INDEX[version_case].baseline_tests == ()
        assert WD1_CASE_INDEX[version_case].baseline_status == "待核"
    assert not any(
        "probe" in str(value).lower()
        for entry in WD1_CASE_INDEX.values()
        for value in (entry.baseline_tests,)
    )
    print(
        "WD1_EVIDENCE "
        + json.dumps(
            {
                "test": "case_index",
                "count": len(WD1_CASE_INDEX),
                "ids": sorted(WD1_CASE_INDEX),
                "indexed": {
                    case_id: {
                        "status": entry.baseline_status,
                        "tests": list(entry.baseline_tests),
                    }
                    for case_id, entry in sorted(WD1_CASE_INDEX.items())
                },
            },
            ensure_ascii=False,
        )
    )
