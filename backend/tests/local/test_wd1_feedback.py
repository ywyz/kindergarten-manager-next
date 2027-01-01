"""Service-level WD1 feedback R1 tests (real services, synthetic clients)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.local import (
    backup_barrier,
    continuity,
    feedback as feedback_api,
    feedback_history,
    profile_service,
)
from app.local.errors import LocalError
from app.local.models import LocalFeedbackHistory, LocalProfile
from app.local.normalize import normalize_initialization
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate, rollback


def _runtime(root: Path) -> LocalRuntime:
    runtime = LocalRuntime(root / "data", credential_root=root / "cred")
    runtime.prepare()
    runtime.app_version = "WD1-G2-03-fixed"
    return runtime


def _initialize(runtime: LocalRuntime) -> str:
    session = runtime.session()
    try:
        profile_service.initialize(
            session,
            normalize_initialization(
                request_id=str(uuid4()),
                display_name="反馈测试教师",
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date="2026-09-07",
                end_date="2026-10-30",
                school_name="WD1 合成幼儿园",
            ),
            as_of_date=date(2026, 9, 8),
        )
        session.commit()
        return session.scalar(select(LocalProfile.id))
    finally:
        session.close()


def _request(runtime: LocalRuntime) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(runtime=runtime, feedback_ssl_context=None)
        )
    )


def _state(runtime: LocalRuntime) -> tuple[int, list[str] | None]:
    connection = sqlite3.connect(str(runtime.db_path))
    try:
        row = connection.execute(
            "SELECT change_seq, changed_modules_json "
            "FROM local_continuity_state"
        ).fetchone()
        assert row is not None
        return (
            int(row[0]),
            json.loads(row[1]) if row[1] is not None else None,
        )
    finally:
        connection.close()


def _row(runtime: LocalRuntime, request_id: str) -> LocalFeedbackHistory | None:
    session = runtime.session()
    try:
        return session.scalars(
            select(LocalFeedbackHistory).where(
                LocalFeedbackHistory.request_id == request_id
            )
        ).one_or_none()
    finally:
        session.close()


def _count(runtime: LocalRuntime) -> int:
    connection = sqlite3.connect(str(runtime.db_path))
    try:
        return int(
            connection.execute(
                "SELECT count(*) FROM local_feedback_history"
            ).fetchone()[0]
        )
    finally:
        connection.close()


def _error(code: str, status: int = 503) -> LocalError:
    error = LocalError("synthetic failure")
    error.code = code
    error.status_code = status
    return error


class _Client:
    def __init__(self, responses: list[object] | None = None):
        self.responses = list(responses or [])
        self.calls: list[str] = []
        self.on_call = None

    def submit_json(self, body: str):
        self.calls.append(body)
        if self.on_call is not None:
            self.on_call(body)
        if not self.responses:
            raise AssertionError("no synthetic response configured")
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def read(self, receipt: str):
        self.calls.append(receipt)
        if self.on_call is not None:
            self.on_call(receipt)
        if not self.responses:
            raise AssertionError("no synthetic reply configured")
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def _success(body: str, *, request_id: str | None = None) -> dict:
    payload = json.loads(body)
    return {
        "submission_id": "22222222-2222-4222-8222-222222222222",
        "request_id": request_id or payload["request_id"],
        "received_at": "2026-12-31T09:00:00+00:00",
        "replayed": False,
    }


def _submit_data(
    request_id: str,
    *,
    content: str = "合成反馈",
    contact: str | None = None,
    diagnostics: list[dict] | None = None,
):
    from uuid import UUID

    return feedback_api.FeedbackSubmitIn(
        request_id=UUID(request_id),
        content=content,
        contact=contact,
        feedback_code=None,
        diagnostics=diagnostics,
    )


def test_feedback_submit_freeze_confirm_replay_and_conflict(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        client = _Client([_success, _success])
        # The first response echoes whatever request id was sent; resolve it.
        first_request = _request(runtime)
        client.responses[0] = {
            "submission_id": "22222222-2222-4222-8222-222222222222",
            "request_id": request_id,
            "received_at": "2026-12-31T09:00:00+00:00",
            "replayed": False,
        }
        client.responses[1] = dict(client.responses[0], replayed=True)
        result = feedback_api.feedback_submit(
            _submit_data(request_id), first_request, client=client
        )
        assert result.request_id == request_id
        assert len(client.calls) == 1
        state = _state(runtime)
        assert state == (2, ["feedback"])
        row = _row(runtime, request_id)
        assert row is not None
        assert row.delivery_state == "confirmed"
        assert row.frozen_body == client.calls[0]
        assert row.server_submission_id == result.submission_id

        # Same request/content replay reuses receipt/body; freeze and confirm
        # both add zero.  Stored body bytes must be identical.
        result2 = feedback_api.feedback_submit(
            _submit_data(request_id), _request(runtime), client=client
        )
        assert result2.replayed is True
        assert len(client.calls) == 2
        assert client.calls[1] == client.calls[0]
        assert _state(runtime) == (2, ["feedback"])
        assert _count(runtime) == 1

        # Same id with different content is a 409 conflict with no send/write.
        with pytest.raises(LocalError) as caught:
            feedback_api.feedback_submit(
                _submit_data(request_id, content="被改动"),
                _request(runtime),
                client=client,
            )
        assert caught.value.code == "FEEDBACK_REQUEST_CONFLICT"
        assert caught.value.status_code == 409
        assert len(client.calls) == 2
        assert _state(runtime) == (2, ["feedback"])
    finally:
        runtime.dispose()


def test_feedback_freeze_failure_rollback_and_barrier_refusal(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        client = _Client([_success])
        original = feedback_history.freeze_intent
        seen = []

        def freeze_then_fail(session, **kwargs):
            original(session, **kwargs)
            connection = sqlite3.connect(str(runtime.db_path))
            try:
                seen.append(
                    connection.execute(
                        "SELECT count(*) FROM local_feedback_history"
                    ).fetchone()[0]
                )
            finally:
                connection.close()
            raise RuntimeError("synthetic freeze failure")

        monkeypatch.setattr(feedback_history, "freeze_intent", freeze_then_fail)
        with pytest.raises(LocalError) as caught:
            feedback_api.feedback_submit(
                _submit_data(request_id), _request(runtime), client=client
            )
        assert caught.value.code == "FEEDBACK_HISTORY_UNAVAILABLE"
        assert seen == [0]
        assert _count(runtime) == 0
        assert client.calls == []
        assert _state(runtime) == (0, None)
        monkeypatch.undo()

        # Barrier refusal prevents both the row and any send.
        barrier = backup_barrier.get_barrier(runtime.data_dir)
        lease = barrier.begin_intent("feedback-barrier-test")
        try:
            with pytest.raises(LocalError) as caught:
                feedback_api.feedback_submit(
                    _submit_data(request_id),
                    _request(runtime),
                    client=client,
                )
            assert caught.value.code == "LOCAL_BACKUP_BUSY"
        finally:
            lease.release()
        assert _count(runtime) == 0
        assert client.calls == []
        assert _state(runtime) == (0, None)
    finally:
        runtime.dispose()


def test_feedback_unknown_retry_confirm_and_late_failure(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        client = _Client(
            [
                _error("FEEDBACK_NETWORK_UNAVAILABLE"),
                _error("FEEDBACK_UPSTREAM_UNAVAILABLE"),
                {"request_id": request_id},
                _error("FEEDBACK_NETWORK_UNAVAILABLE"),
            ]
        )
        client.responses[2] = {
            "submission_id": "33333333-3333-4333-8333-333333333333",
            "request_id": request_id,
            "received_at": "2026-12-31T09:00:00+00:00",
            "replayed": False,
        }
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(request_id), _request(runtime), client=client
            )
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, request_id)
        assert row is not None and row.delivery_state == "result_unknown"
        assert row.last_error == "FEEDBACK_NETWORK_UNAVAILABLE"
        first_body = client.calls[0]

        # Repeated unknown with only a different error code adds zero and does
        # not modify the stored state or last error.
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(request_id), _request(runtime), client=client
            )
        assert client.calls[1] == first_body
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, request_id)
        assert row.last_error == "FEEDBACK_NETWORK_UNAVAILABLE"

        # Confirmation after unknown is the third visible write.
        result = feedback_api.feedback_submit(
            _submit_data(request_id), _request(runtime), client=client
        )
        assert result.submission_id == "33333333-3333-4333-8333-333333333333"
        assert client.calls[2] == first_body
        assert _state(runtime) == (3, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "confirmed"
        assert row.last_error is None
        assert row.server_submission_id == result.submission_id

        # A late network failure on an already-confirmed row must not
        # downgrade or rewrite it.
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(request_id), _request(runtime), client=client
            )
        assert client.calls[3] == first_body
        assert _state(runtime) == (3, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "confirmed"
        assert row.last_error is None
        assert row.server_submission_id == result.submission_id
    finally:
        runtime.dispose()


def test_feedback_response_request_id_mismatch_stays_pending(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        client = _Client(
            [
                {
                    "submission_id": "44444444-4444-4444-8444-444444444444",
                    "request_id": str(uuid4()),
                    "received_at": "2026-12-31T09:00:00+00:00",
                    "replayed": False,
                },
                {
                    "submission_id": "44444444-4444-4444-8444-444444444444",
                    "request_id": request_id,
                    "received_at": "2026-12-31T09:00:00+00:00",
                    "replayed": False,
                },
            ]
        )
        with pytest.raises(LocalError) as caught:
            feedback_api.feedback_submit(
                _submit_data(request_id), _request(runtime), client=client
            )
        assert caught.value.code == "FEEDBACK_UPSTREAM_INVALID"
        assert _state(runtime) == (1, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "pending"
        assert row.server_submission_id is None

        result = feedback_api.feedback_submit(
            _submit_data(request_id), _request(runtime), client=client
        )
        assert result.request_id == request_id
        assert _state(runtime) == (2, ["feedback"])
        assert _row(runtime, request_id).delivery_state == "confirmed"
    finally:
        runtime.dispose()


def test_feedback_legacy_null_body_not_replayed_but_new_id_works(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        legacy_id = str(uuid4())
        session = runtime.session()
        try:
            begin_immediate(session)
            try:
                feedback_history.freeze_intent(
                    session,
                    request_id=legacy_id,
                    receipt="WD1_LEGACY_RECEIPT_0000000000000001",
                    frozen_body=None,
                    content="旧记录",
                    contact=None,
                    app_version="0.1.0",
                    diagnostics_json="null",
                )
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()
        assert _state(runtime) == (1, ["feedback"])
        client = _Client([])
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(legacy_id, content="旧记录"),
                _request(runtime),
                client=client,
            )
        assert client.calls == []
        assert _state(runtime) == (1, ["feedback"])
        legacy = _row(runtime, legacy_id)
        assert legacy is not None
        assert legacy.frozen_body is None
        assert legacy.receipt == "WD1_LEGACY_RECEIPT_0000000000000001"

        new_id = str(uuid4())
        success_client = _Client(
            [
                {
                    "submission_id": "55555555-5555-4555-8555-555555555555",
                    "request_id": new_id,
                    "received_at": "2026-12-31T09:00:00+00:00",
                    "replayed": False,
                }
            ]
        )
        feedback_api.feedback_submit(
            _submit_data(new_id, content="新提交"),
            _request(runtime),
            client=success_client,
        )
        assert _state(runtime) == (3, ["feedback"])
        assert _row(runtime, legacy_id).frozen_body is None
        assert len(success_client.calls) == 1
    finally:
        runtime.dispose()


def test_feedback_branch_write_failures_keep_previous_state(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        # Confirm write failure leaves pending (only freeze N=1) and is advisory.
        request_id = str(uuid4())
        success = {
            "submission_id": "66666666-6666-4666-8666-666666666666",
            "request_id": request_id,
            "received_at": "2026-12-31T09:00:00+00:00",
            "replayed": False,
        }
        original_confirm = feedback_history.mark_confirmed

        def confirm_fail(session, *args, **kwargs):
            original_confirm(session, *args, **kwargs)
            raise RuntimeError("confirm write failure")

        monkeypatch.setattr(
            feedback_history, "mark_confirmed", confirm_fail
        )
        feedback_api.feedback_submit(
            _submit_data(request_id),
            _request(runtime),
            client=_Client([success]),
        )
        row = _row(runtime, request_id)
        assert row.delivery_state == "pending"
        assert _state(runtime) == (1, ["feedback"])
        monkeypatch.undo()

        # Retry same request confirms once (second visible write).
        feedback_api.feedback_submit(
            _submit_data(request_id),
            _request(runtime),
            client=_Client([success]),
        )
        assert _state(runtime) == (2, ["feedback"])
        assert _row(runtime, request_id).delivery_state == "confirmed"

        # Unknown write failure rolls back the unknown note; row stays pending.
        other_id = str(uuid4())
        original_unknown = feedback_history.mark_result_unknown

        def unknown_fail(session, *args, **kwargs):
            original_unknown(session, *args, **kwargs)
            raise RuntimeError("unknown write failure")

        monkeypatch.setattr(
            feedback_history, "mark_result_unknown", unknown_fail
        )
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(other_id),
                _request(runtime),
                client=_Client([_error("FEEDBACK_NETWORK_UNAVAILABLE")]),
            )
        row = _row(runtime, other_id)
        assert row.delivery_state == "pending"
        assert row.last_error is None
        assert _state(runtime) == (3, ["feedback"])
    finally:
        runtime.dispose()


def test_feedback_refresh_reconciles_once_and_ignores_older_reply(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        failing = _Client([_error("FEEDBACK_NETWORK_UNAVAILABLE")])
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(request_id), _request(runtime), client=failing
            )
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, request_id)
        receipt = row.receipt
        assert row.delivery_state == "result_unknown"

        def reply(
            status: str,
            text: str | None,
            at: str | None,
            *,
            submission_id: str = "77777777-7777-4777-8777-777777777777",
        ) -> dict:
            return {
                "submission_id": submission_id,
                "request_id": request_id,
                "status": status,
                "admin_reply": text,
                "replied_at": at,
                "created_at": "2026-12-31T09:00:00+00:00",
            }

        client = _Client(
            [
                reply("resolved", "第一次回复", "2026-12-31T10:00:00+00:00"),
                reply("resolved", "第一次回复", "2026-12-31T10:00:00+00:00"),
                reply("resolved", "更新回复", "2026-12-31T11:00:00+00:00"),
                reply("resolved", "过期回复", "2026-12-31T09:30:00+00:00"),
            ]
        )
        item = feedback_history.refresh_reply(
            runtime.session(), receipt, client=client, runtime=runtime
        )
        assert item["delivery_state"] == "confirmed"
        assert item["admin_reply"] == "第一次回复"
        assert _state(runtime) == (3, ["feedback"])
        # Identical refresh adds zero.
        feedback_history.refresh_reply(
            runtime.session(), receipt, client=client, runtime=runtime
        )
        assert _state(runtime) == (3, ["feedback"])
        # Newer reply adds one.
        feedback_history.refresh_reply(
            runtime.session(), receipt, client=client, runtime=runtime
        )
        assert _state(runtime) == (4, ["feedback"])
        row = _row(runtime, request_id)
        assert row.admin_reply == "更新回复"
        assert row.replied_at.isoformat().startswith("2026-12-31T11:00")
        # Older response cannot overwrite newer reply.
        feedback_history.refresh_reply(
            runtime.session(), receipt, client=client, runtime=runtime
        )
        assert _state(runtime) == (4, ["feedback"])
        row = _row(runtime, request_id)
        assert row.admin_reply == "更新回复"
    finally:
        runtime.dispose()


def test_feedback_refresh_mismatch_network_and_no_lock_during_read(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        success = {
            "submission_id": "88888888-8888-4888-8888-888888888888",
            "request_id": request_id,
            "received_at": "2026-12-31T09:00:00+00:00",
            "replayed": False,
        }
        feedback_api.feedback_submit(
            _submit_data(request_id),
            _request(runtime),
            client=_Client([success]),
        )
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, request_id)
        receipt = row.receipt
        assert row.delivery_state == "confirmed"

        # During network read the barrier is free and no write session is held.
        barrier = backup_barrier.get_barrier(runtime.data_dir)
        probe = _Client([])

        def during_read(_receipt):
            lease = barrier.begin_intent("refresh-network-probe")
            try:
                barrier.acquire_exclusive(lease)
            finally:
                lease.release()

        probe.on_call = during_read
        probe.responses.append(
            {
                "submission_id": success["submission_id"],
                "request_id": request_id,
                "status": "resolved",
                "admin_reply": "回复",
                "replied_at": "2026-12-31T10:00:00+00:00",
            }
        )
        item = feedback_history.refresh_reply(
            runtime.session(), receipt, client=probe, runtime=runtime
        )
        assert item["admin_reply"] == "回复"
        assert _state(runtime) == (3, ["feedback"])

        # Wrong request id / different submission id / network error: no write.
        wrong_request = _Client(
            [
                {
                    "submission_id": success["submission_id"],
                    "request_id": str(uuid4()),
                    "status": "new",
                    "admin_reply": "无效应答",
                    "replied_at": None,
                }
            ]
        )
        with pytest.raises(LocalError) as caught:
            feedback_history.refresh_reply(
                runtime.session(), receipt, client=wrong_request, runtime=runtime
            )
        assert caught.value.code == "FEEDBACK_RECEIPT_MISMATCH"
        assert caught.value.status_code == 409
        wrong_submission = _Client(
            [
                {
                    "submission_id": str(uuid4()),
                    "request_id": request_id,
                    "status": "resolved",
                    "admin_reply": "不应写入",
                    "replied_at": "2026-12-31T11:00:00+00:00",
                }
            ]
        )
        with pytest.raises(LocalError) as caught:
            feedback_history.refresh_reply(
                runtime.session(),
                receipt,
                client=wrong_submission,
                runtime=runtime,
            )
        assert caught.value.code == "FEEDBACK_RECEIPT_MISMATCH"
        with pytest.raises(LocalError) as caught:
            feedback_history.refresh_reply(
                runtime.session(),
                receipt,
                client=_Client([_error("FEEDBACK_NETWORK_UNAVAILABLE")]),
                runtime=runtime,
            )
        assert caught.value.code == "FEEDBACK_NETWORK_UNAVAILABLE"
        assert _state(runtime) == (3, ["feedback"])
        row = _row(runtime, request_id)
        assert row.admin_reply == "回复"
    finally:
        runtime.dispose()


def test_feedback_refresh_concurrent_newer_update_discards_old_response(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(request_id),
                _request(runtime),
                client=_Client([_error("FEEDBACK_NETWORK_UNAVAILABLE")]),
            )
        receipt = _row(runtime, request_id).receipt
        assert _state(runtime) == (2, ["feedback"])
        newer = {
            "submission_id": "99999999-9999-4999-8999-999999999999",
            "request_id": request_id,
            "status": "resolved",
            "admin_reply": "较新回复",
            "replied_at": "2026-12-31T11:00:00+00:00",
        }
        old_response = {
            "submission_id": "99999999-9999-4999-8999-999999999999",
            "request_id": request_id,
            "status": "resolved",
            "admin_reply": "旧应答不应覆盖",
            "replied_at": "2026-12-31T12:00:00+00:00",
        }
        outer = _Client([old_response])

        def concurrent_refresh(_receipt):
            feedback_history.refresh_reply(
                runtime.session(),
                receipt,
                client=_Client([newer]),
                runtime=runtime,
            )

        outer.on_call = concurrent_refresh
        item = feedback_history.refresh_reply(
            runtime.session(), receipt, client=outer, runtime=runtime
        )
        # The concurrent update bumped the row epoch; the waiting response is
        # discarded and the freshly re-read current row is returned.
        assert item["admin_reply"] == "较新回复"
        assert _state(runtime) == (3, ["feedback"])
        row = _row(runtime, request_id)
        assert row.admin_reply == "较新回复"
        assert row.replied_at.isoformat().startswith("2026-12-31T11:00")
    finally:
        runtime.dispose()


def test_feedback_confirm_and_unknown_rejected_after_runtime_swap(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        success = {
            "submission_id": "cacacaca-caca-4aca-8aca-cacacacacaca",
            "request_id": request_id,
            "received_at": "2026-12-31T09:00:00+00:00",
            "replayed": False,
        }
        client = _Client([success])

        def swap(_body):
            runtime.close_engine_keep_lock()
            runtime.reopen_after_restore()

        client.on_call = swap
        feedback_api.feedback_submit(
            _submit_data(request_id), _request(runtime), client=client
        )
        assert _state(runtime) == (1, ["feedback"])
        assert _row(runtime, request_id).delivery_state == "pending"

        other_id = str(uuid4())
        failing = _Client([_error("FEEDBACK_NETWORK_UNAVAILABLE")])
        failing.on_call = swap
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(other_id), _request(runtime), client=failing
            )
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, other_id)
        assert row.delivery_state == "pending"
        assert row.last_error is None
    finally:
        runtime.dispose()


def test_feedback_refresh_rejects_old_runtime_generation(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        with pytest.raises(LocalError):
            feedback_api.feedback_submit(
                _submit_data(request_id),
                _request(runtime),
                client=_Client([_error("FEEDBACK_NETWORK_UNAVAILABLE")]),
            )
        receipt = _row(runtime, request_id).receipt
        assert _state(runtime) == (2, ["feedback"])
        reworked = _Client([])

        def swap_engine(_receipt):
            runtime.close_engine_keep_lock()
            runtime.reopen_after_restore()

        reworked.on_call = swap_engine
        reworked.responses.append(
            {
                "submission_id": "abababab-abab-4bab-8bab-abababababab",
                "request_id": request_id,
                "status": "resolved",
                "admin_reply": "旧运行实例不应写入",
                "replied_at": "2026-12-31T10:00:00+00:00",
            }
        )
        with pytest.raises(LocalError) as caught:
            feedback_history.refresh_reply(
                runtime.session(), receipt, client=reworked, runtime=runtime
            )
        assert caught.value.code == "FEEDBACK_REFRESH_STALE"
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "result_unknown"
        assert row.admin_reply is None
    finally:
        runtime.dispose()


def _seed_result_unknown(runtime: LocalRuntime) -> tuple[str, str]:
    request_id = str(uuid4())
    with pytest.raises(LocalError):
        feedback_api.feedback_submit(
            _submit_data(request_id),
            _request(runtime),
            client=_Client([_error("FEEDBACK_NETWORK_UNAVAILABLE")]),
        )
    row = _row(runtime, request_id)
    assert row is not None and row.delivery_state == "result_unknown"
    return request_id, row.receipt


def _exec_sql(db_path: Path, statement: str) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute(statement)
        connection.commit()
    finally:
        connection.close()


def _reply(
    request_id: str,
    *,
    reply: str,
    status: str = "resolved",
    replied_at: str = "2026-12-31T10:00:00+00:00",
    submission_id: str = "12121212-1212-4212-8212-121212121212",
) -> dict:
    return {
        "submission_id": submission_id,
        "request_id": request_id,
        "status": status,
        "admin_reply": reply,
        "replied_at": replied_at,
    }


def test_feedback_refresh_rejects_generation_swap_at_short_read_close(
    tmp_path,
):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id, receipt = _seed_result_unknown(runtime)
        assert _state(runtime) == (2, ["feedback"])
        client = _Client(
            [_reply(request_id, reply="旧刷新不应写入")]
        )
        session = runtime.session()
        last_close = session.close
        swapped = False

        def boundary():
            nonlocal swapped
            last_close()
            if swapped:
                return
            swapped = True
            runtime.close_engine_keep_lock()
            runtime.reopen_after_restore()
            runtime.launch_id = str(uuid4())

        session.close = boundary
        try:
            with pytest.raises(LocalError) as caught:
                feedback_history.refresh_reply(
                    session, receipt, client=client, runtime=runtime
                )
            assert caught.value.code == "FEEDBACK_REFRESH_STALE"
        finally:
            try:
                session.close()
            except Exception:
                pass
        assert swapped is True
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "result_unknown"
        assert row.admin_reply is None
    finally:
        runtime.dispose()


@pytest.mark.parametrize("window", ["write_session", "write_begin"])
def test_feedback_refresh_rejects_generation_swap_at_new_write_window(
    tmp_path, monkeypatch, window
):
    runtime = _runtime(tmp_path / window)
    try:
        _initialize(runtime)
        request_id, receipt = _seed_result_unknown(runtime)
        assert _state(runtime) == (2, ["feedback"])
        read_session = runtime.session()
        original_session = runtime.session
        swapped = False

        def swap_generation():
            nonlocal swapped
            if swapped:
                return
            swapped = True
            runtime.close_engine_keep_lock()
            runtime.reopen_after_restore()
            runtime.launch_id = str(uuid4())

        client = _Client([_reply(request_id, reply="写窗口旧刷新")])
        if window == "write_session":
            calls = {"count": 0}

            def hooked_session():
                calls["count"] += 1
                if calls["count"] == 1:
                    swap_generation()
                return original_session()

            monkeypatch.setattr(runtime, "session", hooked_session)
        else:
            original_begin = feedback_history.begin_immediate

            def hooked_begin(session):
                if not swapped:
                    swap_generation()
                return original_begin(session)

            monkeypatch.setattr(
                feedback_history, "begin_immediate", hooked_begin
            )
        with pytest.raises(LocalError) as caught:
            feedback_history.refresh_reply(
                read_session, receipt, client=client, runtime=runtime
            )
        assert caught.value.code == "FEEDBACK_REFRESH_STALE"
        assert swapped is True
        assert _state(runtime) == (2, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "result_unknown"
        assert row.admin_reply is None
    finally:
        runtime.dispose()


def test_feedback_low_level_flush_commit_failure_does_not_advance_epoch(
    tmp_path,
):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id, receipt = _seed_result_unknown(runtime)
        assert _state(runtime) == (2, ["feedback"])
        _exec_sql(
            runtime.db_path,
            "CREATE TRIGGER wd1_test_abort_continuity "
            "BEFORE UPDATE ON local_continuity_state "
            "BEGIN SELECT RAISE(ABORT, 'injected continuity failure'); END",
        )
        observed: list[bool] = []
        outer = _Client([_reply(request_id, reply="提交后回复")])

        def during_read(_receipt):
            session = runtime.session()
            begin_immediate(session)
            try:
                changed = feedback_history.mark_confirmed(
                    session,
                    request_id,
                    server_submission_id=(
                        "12121212-1212-4212-8212-121212121212"
                    ),
                    received_at="2026-12-31T09:00:00+00:00",
                )
                assert changed is True
                with pytest.raises(continuity.ContinuityStateError):
                    session.commit()
                observed.append(True)
            finally:
                rollback(session)
                session.close()
            _exec_sql(
                runtime.db_path,
                "DROP TRIGGER wd1_test_abort_continuity",
            )

        outer.on_call = during_read
        item = feedback_history.refresh_reply(
            runtime.session(), receipt, client=outer, runtime=runtime
        )
        assert observed == [True]
        assert item["delivery_state"] == "confirmed"
        assert item["admin_reply"] == "提交后回复"
        assert _state(runtime) == (3, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "confirmed"
        assert row.admin_reply == "提交后回复"
    finally:
        runtime.dispose()


def test_feedback_refresh_flush_commit_failure_does_not_advance_epoch(
    tmp_path,
):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id, receipt = _seed_result_unknown(runtime)
        assert _state(runtime) == (2, ["feedback"])
        _exec_sql(
            runtime.db_path,
            "CREATE TRIGGER wd1_test_abort_continuity "
            "BEFORE UPDATE ON local_continuity_state "
            "BEGIN SELECT RAISE(ABORT, 'injected continuity failure'); END",
        )
        observed: list[bool] = []
        outer = _Client([_reply(request_id, reply="外层回复")])

        def during_read(_receipt):
            inner = _Client([_reply(request_id, reply="失败内层")])
            with pytest.raises(continuity.ContinuityStateError):
                feedback_history.refresh_reply(
                    runtime.session(), receipt, client=inner, runtime=runtime
                )
            observed.append(True)
            _exec_sql(
                runtime.db_path,
                "DROP TRIGGER wd1_test_abort_continuity",
            )

        outer.on_call = during_read
        item = feedback_history.refresh_reply(
            runtime.session(), receipt, client=outer, runtime=runtime
        )
        assert observed == [True]
        assert item["delivery_state"] == "confirmed"
        assert item["admin_reply"] == "外层回复"
        assert _state(runtime) == (3, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "confirmed"
        assert row.admin_reply == "外层回复"
    finally:
        runtime.dispose()


def test_feedback_refresh_aba_direct_mutation_still_invalidates(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id, receipt = _seed_result_unknown(runtime)
        assert _state(runtime) == (2, ["feedback"])
        outer = _Client([_reply(request_id, reply="ABA旧回复")])

        def during_read(_receipt):
            for status in ("resolved", None):
                session = runtime.session()
                begin_immediate(session)
                try:
                    row = session.scalars(
                        select(LocalFeedbackHistory).where(
                            LocalFeedbackHistory.request_id == request_id
                        )
                    ).one()
                    row.status = status
                    session.commit()
                finally:
                    session.close()
            # Visible status is back to its original None, but two successful
            # commits occurred and the epoch must have advanced twice.
            assert _state(runtime) == (4, ["feedback"])

        outer.on_call = during_read
        item = feedback_history.refresh_reply(
            runtime.session(), receipt, client=outer, runtime=runtime
        )
        # The stale response is discarded and the current row is returned.
        assert item["delivery_state"] == "result_unknown"
        assert item["status"] is None
        assert item["admin_reply"] is None
        assert _state(runtime) == (4, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "result_unknown"
        assert row.status is None
        assert row.admin_reply is None
    finally:
        runtime.dispose()


def test_feedback_trusted_confirm_preserves_newer_reply(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        _initialize(runtime)
        request_id = str(uuid4())
        submission_id = "34343434-3434-4434-8434-343434343434"
        outer = _Client(
            [
                {
                    "submission_id": submission_id,
                    "request_id": request_id,
                    "received_at": "2026-12-31T09:00:00+00:00",
                    "replayed": False,
                }
            ]
        )

        def during_send(_body):
            # Another path records unknown, then a refresh confirms with a
            # newer administrator reply, before the original send returns.
            with pytest.raises(LocalError):
                feedback_api.feedback_submit(
                    _submit_data(request_id),
                    _request(runtime),
                    client=_Client(
                        [_error("FEEDBACK_NETWORK_UNAVAILABLE")]
                    ),
                )
            row = _row(runtime, request_id)
            assert row.receipt
            item = feedback_history.refresh_reply(
                runtime.session(),
                row.receipt,
                client=_Client(
                    [
                        _reply(
                            request_id,
                            reply="较新的管理员回复",
                            submission_id=submission_id,
                        )
                    ]
                ),
                runtime=runtime,
            )
            assert item["delivery_state"] == "confirmed"

        outer.on_call = during_send
        result = feedback_api.feedback_submit(
            _submit_data(request_id), _request(runtime), client=outer
        )
        assert result.submission_id == submission_id
        assert _state(runtime) == (3, ["feedback"])
        row = _row(runtime, request_id)
        assert row.delivery_state == "confirmed"
        assert row.admin_reply == "较新的管理员回复"
    finally:
        runtime.dispose()
