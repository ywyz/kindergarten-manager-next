"""Local online-feedback history and the receipt-scoped reply read.

The teacher's own submission history lives in the local SQLite profile so it
survives an offline reopen: each row keeps the private per-submission receipt,
the teacher's content/contact and the last known administrator reply and
processing status.  The receipt is local-only — it is never displayed, logged
or sent anywhere except back to the collaboration service to read that one
submission's reply.

Reading the reply reuses the same fixed-origin HTTPS discipline as submission
(`POST /api/collaboration/feedback/receipt`).  Only the receipt addresses a
submission: no public submission id, request id or contact value is ever used
as a lookup key, so nothing can be enumerated.  A successful read updates the
local history row; an unknown receipt is a controlled refusal that leaves the
stored history untouched.
"""

from __future__ import annotations

import json
import secrets
import ssl
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.local.collaboration_proxy import _NoRedirect
from app.local.errors import LocalError
from app.local.feedback import (
    FEEDBACK_TIMEOUT_SECONDS,
    _resolve_feedback_origin,
)
from app.local.models import LocalFeedbackHistory
from app.local.base import utc_now
from app.local.tx import begin_immediate, begin_read, rollback

MAX_HISTORY_ITEMS = 50
MAX_RECEIPT_CHARS = 128
_RECEIPT_LOOKUP_PATH = "/api/collaboration/feedback/receipt"
_RECEIPT_DELETE_PATH = "/api/collaboration/feedback/receipt/delete"
_RECEIPT_MAX_RESPONSE_BYTES = 32 * 1024


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LocalFeedbackHistoryItem(_StrictModel):
    request_id: str
    content: str
    contact: str | None = None
    app_version: str | None = None
    status: str | None = None
    admin_reply: str | None = None
    replied_at: str | None = None
    created_at: str
    # pending / confirmed / result_unknown: the panel shows this distinctly so
    # a lost response is never presented as a saved history entry.
    delivery_state: str = "pending"


class LocalFeedbackHistoryOut(_StrictModel):
    items: list[LocalFeedbackHistoryItem]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def new_receipt() -> str:
    """A high-entropy private receipt (URL-safe, 20–128 chars)."""
    return secrets.token_urlsafe(32)


def get_intent(session: Session, request_id: str) -> LocalFeedbackHistory | None:
    """The persisted intent for this request, if this desktop already has one."""
    return session.scalars(
        select(LocalFeedbackHistory).where(
            LocalFeedbackHistory.request_id == request_id
        )
    ).one_or_none()


def existing_receipt(session: Session, request_id: str) -> str | None:
    """The receipt already stored for this request, so a retry reuses it."""
    return session.scalars(
        select(LocalFeedbackHistory.receipt).where(
            LocalFeedbackHistory.request_id == request_id
        )
    ).one_or_none()


_EPOCH_LOCK = threading.RLock()
_ROW_EPOCHS: dict[tuple[Any, ...], int] = {}
_EPOCH_LOCKS: dict[tuple[Any, ...], threading.RLock] = {}
_PENDING_EPOCH_KEY = "_wd1_feedback_epoch_pending"
_UNSET = object()


def _archive_identity(session: Session) -> tuple[str, str] | None:
    try:
        present = session.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='local_continuity_state'"
            )
        ).first()
    except Exception as exc:  # noqa: BLE001 - archive query must fail closed
        raise _receipt_error(
            503,
            "FEEDBACK_HISTORY_UNAVAILABLE",
            "本机档案身份不可用，未写入反馈",
        ) from exc
    if present is None:
        # Legacy/in-memory unit schemas without a continuity archive keep the
        # existing no-archive path.
        return None
    try:
        rows = session.execute(
            text(
                "SELECT profile_id, lineage_id FROM local_continuity_state"
            )
        ).all()
    except Exception as exc:  # noqa: BLE001 - real archive errors fail closed
        raise _receipt_error(
            503,
            "FEEDBACK_HISTORY_UNAVAILABLE",
            "本机档案身份不可用，未写入反馈",
        ) from exc
    if not rows:
        # An initialized profile without its identity row is a broken archive,
        # not the legacy "no archive" path.
        try:
            profile = session.execute(
                text("SELECT 1 FROM local_profile LIMIT 1")
            ).first()
        except Exception as exc:  # noqa: BLE001
            raise _receipt_error(
                503,
                "FEEDBACK_HISTORY_UNAVAILABLE",
                "本机档案身份不可用，未写入反馈",
            ) from exc
        if profile is not None:
            raise _receipt_error(
                503,
                "FEEDBACK_HISTORY_UNAVAILABLE",
                "本机档案身份异常，未写入反馈",
            )
        return None
    if len(rows) != 1:
        raise _receipt_error(
            503,
            "FEEDBACK_HISTORY_UNAVAILABLE",
            "本机档案身份异常，未写入反馈",
        )
    profile_id, lineage_id = rows[0]
    if (
        not isinstance(profile_id, str)
        or not profile_id
        or not isinstance(lineage_id, str)
        or not lineage_id
    ):
        raise _receipt_error(
            503,
            "FEEDBACK_HISTORY_UNAVAILABLE",
            "本机档案身份异常，未写入反馈",
        )
    return (profile_id, lineage_id)


def _epoch_key(
    archive: tuple[str, str] | None,
    *,
    row_id: str,
    request_id: str,
    receipt: str,
) -> tuple[Any, ...]:
    return (
        "feedback-epoch",
        archive,
        str(row_id),
        str(request_id),
        str(receipt),
    )


def _epoch_value(key: tuple[Any, ...]) -> int:
    with _EPOCH_LOCK:
        return int(_ROW_EPOCHS.get(key, 0))


def _bump_epoch(key: tuple[Any, ...]) -> None:
    with _EPOCH_LOCK:
        _ROW_EPOCHS[key] = int(_ROW_EPOCHS.get(key, 0)) + 1


def _epoch_lock_for(key: tuple[Any, ...]) -> threading.RLock:
    with _EPOCH_LOCK:
        lock = _EPOCH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _EPOCH_LOCKS[key] = lock
        return lock


@contextmanager
def _row_epoch_lock(key: tuple[Any, ...]):
    lock = _epoch_lock_for(key)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


def _add_pending_epoch(session: Session, key: tuple[Any, ...]) -> bool:
    pending = session.info.get(_PENDING_EPOCH_KEY)
    if pending is None:
        pending = {}
        session.info[_PENDING_EPOCH_KEY] = pending
    if key in pending:
        return False
    lock = _epoch_lock_for(key)
    lock.acquire()
    pending[key] = lock
    return True


def _remove_pending_epoch(
    session: Session, key: tuple[Any, ...], *, added: bool
) -> None:
    if not added:
        return
    pending = session.info.get(_PENDING_EPOCH_KEY)
    if not pending:
        return
    lock = pending.pop(key, None)
    if lock is not None:
        lock.release()


def _finalize_pending_epochs(session: Session) -> None:
    pending = session.info.pop(_PENDING_EPOCH_KEY, None)
    if not pending:
        return
    for key, lock in reversed(list(pending.items())):
        try:
            _bump_epoch(key)
        finally:
            lock.release()


def _discard_pending_epochs(session: Session) -> None:
    pending = session.info.pop(_PENDING_EPOCH_KEY, None)
    if not pending:
        return
    for _key, lock in reversed(list(pending.items())):
        lock.release()


@event.listens_for(Session, "before_flush")
def _feedback_before_flush(session: Session, flush_context, instances) -> None:  # noqa: ANN001
    # Any committed ORM modification of an existing feedback row also advances
    # the per-row epoch (including controlled ABA simulations), even if it did
    # not go through mark_confirmed/mark_result_unknown.
    dirty = [
        obj
        for obj in list(session.dirty) + list(session.deleted)
        if isinstance(obj, LocalFeedbackHistory)
    ]
    if not dirty:
        return
    for obj in dirty:
        key = _row_epoch_key(session, obj)
        _add_pending_epoch(session, key)


@event.listens_for(Session, "after_commit")
def _feedback_after_commit(session: Session) -> None:
    if session.in_nested_transaction():
        return
    if session.info.get(_PENDING_EPOCH_KEY):
        _finalize_pending_epochs(session)


@event.listens_for(Session, "after_rollback")
def _feedback_after_rollback(session: Session) -> None:
    if session.in_nested_transaction():
        return
    if session.info.get(_PENDING_EPOCH_KEY):
        _discard_pending_epochs(session)


@event.listens_for(Session, "after_transaction_end")
def _feedback_after_transaction_end(session: Session, transaction) -> None:  # noqa: ANN001
    if getattr(transaction, "parent", None) is not None:
        return
    if session.info.get(_PENDING_EPOCH_KEY):
        _discard_pending_epochs(session)


def _row_epoch_key(session: Session, row: LocalFeedbackHistory) -> tuple[Any, ...]:
    return _epoch_key(
        _archive_identity(session),
        row_id=row.id,
        request_id=row.request_id,
        receipt=row.receipt,
    )


def _runtime_generation(runtime: Any) -> tuple[Any, ...] | None:
    if runtime is None:
        return None
    # Keep the actual engine object strongly referenced: Python may reuse an
    # id after disposal, but a new engine can never be the same object.
    return (
        id(runtime),
        getattr(runtime, "launch_id", None),
        getattr(runtime, "_engine", None),
    )


def current_archive_identity(session: Session) -> tuple[str, str] | None:
    return _archive_identity(session)


def current_runtime_generation(
    runtime: Any, *, session: Session | None = None
) -> tuple[Any, ...] | None:
    generation = _runtime_generation(runtime)
    if session is not None:
        if runtime is None:
            return None
        try:
            actual = session.connection().engine
        except Exception:  # noqa: BLE001 - retired/unavailable session
            return None
        if getattr(runtime, "_engine", None) is not actual:
            return None
    return generation


def _parse_reply_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _history_item(row: LocalFeedbackHistory) -> dict[str, Any]:
    return {
        "request_id": row.request_id,
        "content": row.content,
        "contact": row.contact,
        "app_version": row.app_version,
        "status": row.status,
        "admin_reply": row.admin_reply,
        "replied_at": _iso(row.replied_at),
        "created_at": _iso(row.created_at) or "",
        "delivery_state": row.delivery_state,
    }


def _intent_conflict_error() -> LocalError:
    return _receipt_error(
        409,
        "FEEDBACK_REQUEST_CONFLICT",
        "同一反馈请求 ID 已用于不同内容，原反馈不会被替换",
    )


def _legacy_intent_unavailable() -> LocalError:
    return _receipt_error(
        409,
        "FEEDBACK_REQUEST_CONFLICT",
        "历史反馈缺少原始请求体，不能自动重放；请使用新的请求号",
    )


def _valid_frozen_body(existing: LocalFeedbackHistory) -> bool:
    if existing.frozen_body is None:
        return False
    try:
        body = json.loads(existing.frozen_body)
    except (TypeError, ValueError):
        return False
    if not isinstance(body, dict):
        return False
    if body.get("request_id") != existing.request_id:
        return False
    if body.get("receipt") != existing.receipt:
        return False
    if body.get("content") != existing.content:
        return False
    if body.get("contact") != existing.contact:
        return False
    stored_diagnostics = existing.diagnostics_json
    if stored_diagnostics is None:
        stored_diagnostics = "null"
    try:
        stored_value = json.loads(stored_diagnostics)
    except (TypeError, ValueError):
        return False
    if body.get("diagnostics") != stored_value:
        return False
    return True


def valid_frozen_intent(existing: LocalFeedbackHistory) -> bool:
    """True only when the stored body provably belongs to this local intent."""
    return _valid_frozen_body(existing)


def freeze_intent(
    session: Session,
    *,
    request_id: str,
    receipt: str,
    frozen_body: str | None,
    content: str,
    contact: str | None,
    app_version: str | None,
    diagnostics_json: str | None = None,
) -> LocalFeedbackHistory:
    """Stage the pending intent (receipt + frozen body) in the outer transaction.

    This helper only adds/flushes; the outer orchestrator owns the explicit
    write transaction, barrier seat, commit, rollback and N update.
    """
    existing = get_intent(session, request_id)
    if existing is not None:
        return existing
    now = utc_now()
    row = LocalFeedbackHistory(
        id=uuid4().hex,
        request_id=request_id,
        receipt=receipt,
        frozen_body=frozen_body,
        diagnostics_json=diagnostics_json,
        delivery_state="pending",
        content=content,
        contact=contact,
        app_version=app_version,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.flush()
    return row


def _matches_expected_target(
    session: Session,
    *,
    runtime: Any = _UNSET,
    expected_generation: Any = _UNSET,
    expected_archive: Any = _UNSET,
) -> bool:
    if expected_archive is not _UNSET:
        if _archive_identity(session) != expected_archive:
            return False
    if expected_generation is not _UNSET:
        if runtime is _UNSET:
            return False
        if _runtime_generation(runtime) != expected_generation:
            return False
        if isinstance(expected_generation, tuple) and len(expected_generation) >= 3:
            expected_engine = expected_generation[2]
            if expected_engine is not None:
                try:
                    actual_engine = session.connection().engine
                except Exception:  # noqa: BLE001 - retired/unavailable session
                    return False
                if actual_engine is not expected_engine:
                    return False
    return True


def mark_confirmed(
    session: Session,
    request_id: str,
    *,
    server_submission_id: str,
    received_at: str,
    expected_receipt: object = _UNSET,
    expected_archive: object = _UNSET,
    runtime: Any = _UNSET,
    expected_generation: object = _UNSET,
) -> bool:
    """Advance a pending/unknown intent to confirmed; never overwrite reply.

    Duplicate confirmations and an already confirmed row are strict no-ops.
    A conflicting server submission id, wrong receipt/request row, archive
    switch or runtime generation change is refused without writing.  Returns
    True only when the current transaction changed the row.
    """
    row = get_intent(session, request_id)
    if row is None:
        return False
    if expected_receipt is not _UNSET and row.receipt != expected_receipt:
        return False
    if not _matches_expected_target(
        session,
        runtime=runtime,
        expected_generation=expected_generation,
        expected_archive=expected_archive,
    ):
        return False
    if row.delivery_state == "confirmed":
        return False
    if (
        row.server_submission_id is not None
        and row.server_submission_id != server_submission_id
    ):
        return False
    key = _row_epoch_key(session, row)
    added = _add_pending_epoch(session, key)
    try:
        row.delivery_state = "confirmed"
        row.server_submission_id = server_submission_id
        row.received_at = received_at
        row.last_error = None
        row.updated_at = utc_now()
        session.flush()
    except BaseException:
        _remove_pending_epoch(session, key, added=added)
        raise
    return True


def mark_result_unknown(
    session: Session,
    request_id: str,
    code: str,
    *,
    expected_receipt: object = _UNSET,
    expected_archive: object = _UNSET,
    runtime: Any = _UNSET,
    expected_generation: object = _UNSET,
) -> bool:
    """Mark only a still-pending intent unknown; confirmed never downgrades.

    Repeated unknown results (including error-code-only changes) are no-ops.
    Returns True only when the current transaction changed the row.
    """
    row = get_intent(session, request_id)
    if row is None:
        return False
    if expected_receipt is not _UNSET and row.receipt != expected_receipt:
        return False
    if not _matches_expected_target(
        session,
        runtime=runtime,
        expected_generation=expected_generation,
        expected_archive=expected_archive,
    ):
        return False
    if row.delivery_state != "pending":
        return False
    key = _row_epoch_key(session, row)
    added = _add_pending_epoch(session, key)
    try:
        row.delivery_state = "result_unknown"
        row.last_error = str(code or "FEEDBACK_UNKNOWN")[:80]
        row.updated_at = utc_now()
        session.flush()
    except BaseException:
        _remove_pending_epoch(session, key, added=added)
        raise
    return True


def list_local_feedback(session: Session) -> list[dict[str, Any]]:
    """Most recent submissions this desktop made (bounded, newest first)."""
    rows = session.scalars(
        select(LocalFeedbackHistory)
        .order_by(
            LocalFeedbackHistory.created_at.desc(), LocalFeedbackHistory.id.desc()
        )
        .limit(MAX_HISTORY_ITEMS)
    ).all()
    return [
        {
            "request_id": row.request_id,
            "content": row.content,
            "contact": row.contact,
            "app_version": row.app_version,
            "status": row.status,
            "admin_reply": row.admin_reply,
            "replied_at": _iso(row.replied_at),
            "created_at": _iso(row.created_at) or "",
            "delivery_state": row.delivery_state,
        }
        for row in rows
    ]


class ReceiptClient:
    """Fixed-origin HTTPS client for the one receipt read."""

    def __init__(
        self,
        origin: str | None,
        *,
        ssl_context: ssl.SSLContext | None = None,
        timeout: float = FEEDBACK_TIMEOUT_SECONDS,
    ) -> None:
        self._origin = origin
        self._timeout = timeout
        self._ssl_context = ssl_context

    def read(self, receipt: str) -> dict[str, Any]:
        return self._post(_RECEIPT_LOOKUP_PATH, receipt)

    def delete(self, receipt: str) -> dict[str, Any]:
        """Delete exactly this receipt's submission on the collaboration service.

        Same fixed-origin HTTPS client, no redirects and the receipt as the only
        key, so a reset can remove only feedback this machine still holds a
        private receipt for.  An *already-deleted* submission and an *older
        service that has no delete route* both answer 404; they are distinguished
        below so a missing route is reported as retryable rather than mistaken
        for a successful delete, and a repeated delete is still a clean no-op.
        """
        try:
            return self._post(_RECEIPT_DELETE_PATH, receipt)
        except LocalError as exc:
            if getattr(exc, "status_code", None) == 404:
                if getattr(exc, "code", "") == "FEEDBACK_RECEIPT_INVALID":
                    # The service knows the route and says the row is gone: a
                    # repeated delete is the desired end state, not an error.
                    return {"deleted": 0}
                # 404 without that service code means this deployment has no
                # delete route yet.  Report it as unavailable/retryable.
                raise _receipt_error(
                    503,
                    "FEEDBACK_DELETE_UNAVAILABLE",
                    "反馈服务暂不支持删除，请稍后重试",
                ) from exc
            raise

    def _post(self, path: str, receipt: str) -> dict[str, Any]:
        if self._origin is None:
            raise _receipt_error(
                503, "FEEDBACK_NOT_CONFIGURED", "未配置反馈服务地址，请联系部署方"
            )
        body = json.dumps(
            {"receipt": receipt}, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{self._origin}{path}",
            data=body,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "Content-Type": "application/json",
                "User-Agent": "KGM-Desktop-Feedback/1",
            },
            method="POST",
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirect(),
            urllib.request.HTTPSHandler(
                context=self._ssl_context or ssl.create_default_context()
            ),
        )
        try:
            with opener.open(request, timeout=self._timeout) as response:
                status_code = response.status
                content_type = response.headers.get_content_type()
                raw = response.read(_RECEIPT_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc)
            raise AssertionError("unreachable")
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError):
            raise _receipt_error(
                503,
                "FEEDBACK_NETWORK_UNAVAILABLE",
                "暂时无法连接反馈服务，请稍后刷新答复",
            ) from None
        if status_code != 200:
            raise _receipt_error(
                503, "FEEDBACK_UPSTREAM_UNAVAILABLE", "反馈服务暂时不可用"
            )
        if content_type != "application/json" or len(raw) > _RECEIPT_MAX_RESPONSE_BYTES:
            raise _receipt_error(
                502, "FEEDBACK_UPSTREAM_INVALID", "反馈服务返回了无法识别的结果"
            )
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _receipt_error(
                502, "FEEDBACK_UPSTREAM_INVALID", "反馈服务返回了无法识别的结果"
            ) from None
        if not isinstance(value, dict):
            raise _receipt_error(
                502, "FEEDBACK_UPSTREAM_INVALID", "反馈服务返回了无法识别的结果"
            )
        return value

    def _raise_http_error(self, exc: urllib.error.HTTPError) -> None:
        try:
            if 300 <= exc.code < 400:
                raise _receipt_error(
                    502, "FEEDBACK_UPSTREAM_REDIRECT", "反馈服务返回了不允许的跳转"
                ) from None
            code = None
            try:
                raw = exc.read(_RECEIPT_MAX_RESPONSE_BYTES + 1)
                payload = json.loads(raw.decode("utf-8"))
                error = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(error, dict) and isinstance(error.get("code"), str):
                    code = error["code"]
            except Exception:  # noqa: BLE001 - untrusted error body
                code = None
            if code == "FEEDBACK_RECEIPT_INVALID" or exc.code == 404:
                raise _receipt_error(
                    404,
                    "FEEDBACK_RECEIPT_INVALID",
                    "没有找到该反馈，或回执与本机保存的不一致",
                ) from None
            raise _receipt_error(
                503, "FEEDBACK_UPSTREAM_UNAVAILABLE", "反馈服务暂时不可用"
            ) from None
        finally:
            try:
                exc.close()
            except OSError:
                pass


def _receipt_error(status_code: int, code: str, message: str) -> LocalError:
    error = LocalError(message)
    error.status_code = status_code
    error.code = code
    return error


def create_receipt_client(ssl_context: ssl.SSLContext | None = None) -> ReceiptClient:
    origin, _code, _message = _resolve_feedback_origin()
    return ReceiptClient(origin, ssl_context=ssl_context)


def get_receipt_client(request: Request) -> ReceiptClient:
    context = getattr(request.app.state, "feedback_ssl_context", None)
    return create_receipt_client(ssl_context=context)


def _refresh_stale() -> LocalError:
    return _receipt_error(
        409,
        "FEEDBACK_REFRESH_STALE",
        "本机档案或运行实例已变化，旧答复未写入",
    )


def _snapshot_for_refresh(
    session: Session,
    *,
    receipt: str | None = None,
    request_id: str | None = None,
    expected_request_id: str | None = None,
    runtime: Any = None,
) -> dict[str, Any]:
    # The snapshot runs inside an explicit read transaction.  Bind the actual
    # session engine and runtime generation while this real read connection is
    # still held; never derive generation after session.close().
    try:
        actual_engine = session.connection().engine
    except Exception as exc:  # noqa: BLE001 - retired/unavailable read session
        raise _refresh_stale() from exc
    generation = _runtime_generation(runtime)
    if runtime is not None:
        if (
            generation is None
            or getattr(runtime, "_engine", None) is not actual_engine
        ):
            raise _refresh_stale()
    if receipt is not None:
        row = session.scalars(
            select(LocalFeedbackHistory).where(
                LocalFeedbackHistory.receipt == receipt
            )
        ).one_or_none()
    else:
        row = session.scalars(
            select(LocalFeedbackHistory).where(
                LocalFeedbackHistory.request_id == request_id
            )
        ).one_or_none()
    if row is None:
        if request_id is not None and receipt is None:
            raise _receipt_error(
                404, "FEEDBACK_HISTORY_NOT_FOUND", "没有找到该反馈记录"
            )
        raise _receipt_error(
            404,
            "FEEDBACK_RECEIPT_INVALID",
            "本机没有该反馈的回执记录",
        )
    if expected_request_id is not None and row.request_id != expected_request_id:
        raise _receipt_error(
            404, "FEEDBACK_HISTORY_NOT_FOUND", "没有找到该反馈记录"
        )
    archive = _archive_identity(session)
    epoch_key = _epoch_key(
        archive,
        row_id=row.id,
        request_id=row.request_id,
        receipt=row.receipt,
    )
    return {
        "row_id": row.id,
        "request_id": row.request_id,
        "receipt": row.receipt,
        "archive": archive,
        "epoch_key": epoch_key,
        "epoch": _epoch_value(epoch_key),
        "engine": actual_engine,
        "runtime_generation": generation,
    }


def _parse_receipt_answer(
    value: object, *, expected_request_id: str
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _receipt_error(
            502, "FEEDBACK_UPSTREAM_INVALID", "反馈服务返回了无法识别的结果"
        )
    submission_id = value.get("submission_id")
    server_request_id = value.get("request_id")
    status = value.get("status")
    if (
        not isinstance(submission_id, str)
        or not isinstance(server_request_id, str)
        or not isinstance(status, str)
    ):
        raise _receipt_error(
            502, "FEEDBACK_UPSTREAM_INVALID", "反馈服务返回了无法识别的结果"
        )
    if status not in ("new", "processing", "resolved"):
        raise _receipt_error(
            502, "FEEDBACK_UPSTREAM_INVALID", "反馈服务返回了无法识别的结果"
        )
    if server_request_id != expected_request_id:
        raise _receipt_error(
            409,
            "FEEDBACK_RECEIPT_MISMATCH",
            "回执对应的反馈与本机记录不一致，未更新",
        )
    reply = value.get("admin_reply")
    return {
        "submission_id": submission_id,
        "request_id": server_request_id,
        "status": status,
        "admin_reply": reply if isinstance(reply, str) and reply else None,
        "replied_at": _parse_reply_time(value.get("replied_at")),
    }


def _verify_refresh_target(
    session: Session, runtime: Any, snapshot: dict[str, Any]
) -> None:
    try:
        actual_engine = session.connection().engine
    except Exception as exc:  # noqa: BLE001 - retired/unavailable session
        raise _refresh_stale() from exc
    if actual_engine is not snapshot.get("engine"):
        raise _refresh_stale()
    if runtime is not None:
        if getattr(runtime, "_engine", None) is not actual_engine:
            raise _refresh_stale()
        if _runtime_generation(runtime) != snapshot["runtime_generation"]:
            raise _refresh_stale()


def _runtime_target_changed(runtime: Any, snapshot: dict[str, Any]) -> bool:
    if runtime is None:
        return False
    if _runtime_generation(runtime) != snapshot.get("runtime_generation"):
        return True
    return getattr(runtime, "_engine", None) is not snapshot.get("engine")


def _refresh_core(
    bind,
    runtime: Any,
    snapshot: dict[str, Any],
    *,
    client: ReceiptClient,
    parsed: dict[str, Any],
) -> dict[str, Any]:
    try:
        if runtime is not None:
            write_session = runtime.session()
        else:
            write_session = sessionmaker(
                bind=snapshot["engine"],
                autocommit=False,
                autoflush=False,
                expire_on_commit=False,
            )()
    except Exception as exc:  # noqa: BLE001 - runtime retired/unavailable
        raise _refresh_stale() from exc
    try:
        try:
            begin_immediate(write_session)
        except LocalError:
            if _runtime_target_changed(runtime, snapshot):
                raise _refresh_stale() from None
            raise
        except Exception as exc:  # noqa: BLE001 - old engine retired mid-open
            if _runtime_target_changed(runtime, snapshot):
                raise _refresh_stale() from exc
            raise
        _verify_refresh_target(write_session, runtime, snapshot)
        with _row_epoch_lock(snapshot["epoch_key"]):
            _verify_refresh_target(write_session, runtime, snapshot)
            row = write_session.get(
                LocalFeedbackHistory,
                snapshot["row_id"],
                populate_existing=True,
            )
            if row is None:
                raise _receipt_error(
                    404,
                    "FEEDBACK_RECEIPT_INVALID",
                    "本机没有该反馈的回执记录",
                )
            archive_now = _archive_identity(write_session)
            if (
                archive_now != snapshot["archive"]
                or row.request_id != snapshot["request_id"]
                or row.receipt != snapshot["receipt"]
            ):
                raise _refresh_stale()
            epoch_key = _epoch_key(
                archive_now,
                row_id=row.id,
                request_id=row.request_id,
                receipt=row.receipt,
            )
            if epoch_key != snapshot["epoch_key"]:
                raise _refresh_stale()
            if _epoch_value(epoch_key) != snapshot["epoch"]:
                # A newer committed change/ABA superseded this response.
                current_item = _history_item(row)
                rollback(write_session)
                return current_item
            submission_id = parsed["submission_id"]
            if (
                row.server_submission_id is not None
                and row.server_submission_id != submission_id
            ):
                raise _receipt_error(
                    409,
                    "FEEDBACK_RECEIPT_MISMATCH",
                    "回执对应的反馈与本机记录不一致，未更新",
                )
            before = (
                row.delivery_state,
                row.status,
                row.admin_reply,
                row.replied_at,
                row.server_submission_id,
            )
            desired_status = parsed["status"]
            desired_reply = parsed["admin_reply"]
            desired_time = parsed["replied_at"]
            apply_reply = True
            if row.replied_at is not None:
                if desired_time is None or desired_time < row.replied_at:
                    apply_reply = False
                elif desired_time == row.replied_at:
                    apply_reply = (
                        row.status == desired_status
                        and row.admin_reply == desired_reply
                    )
            if apply_reply:
                row.status = desired_status
                row.admin_reply = desired_reply
                row.replied_at = desired_time
            if row.delivery_state != "confirmed":
                row.delivery_state = "confirmed"
                row.last_error = None
            elif row.last_error is not None:
                row.last_error = None
            if row.server_submission_id is None:
                row.server_submission_id = submission_id
            after = (
                row.delivery_state,
                row.status,
                row.admin_reply,
                row.replied_at,
                row.server_submission_id,
            )
            if after == before:
                current_item = _history_item(row)
                rollback(write_session)
                return current_item
            # Register the epoch advance through the same commit hook as other
            # writers: flush alone must not count as success.
            _add_pending_epoch(write_session, epoch_key)
            row.updated_at = utc_now()
            write_session.flush()
            _verify_refresh_target(write_session, runtime, snapshot)
            write_session.commit()
            # after_commit advanced and released its pending reference while
            # the outer per-row lock remained held; release happens on exit.
        return _history_item(row)
    except BaseException:
        rollback(write_session)
        raise
    finally:
        write_session.close()


def _short_read_and_refresh(
    session: Session,
    *,
    runtime: Any,
    receipt: str | None = None,
    request_id: str | None = None,
    expected_request_id: str | None = None,
    client: ReceiptClient | None = None,
) -> dict[str, Any]:
    try:
        begin_read(session)
        snapshot = _snapshot_for_refresh(
            session,
            receipt=receipt,
            request_id=request_id,
            expected_request_id=expected_request_id,
            runtime=runtime,
        )
    finally:
        session.close()
    resolved = client or create_receipt_client()
    # Network I/O happens after the read transaction was closed and before the
    # new write session acquires the barrier/real write transaction.
    value = resolved.read(snapshot["receipt"])
    parsed = _parse_receipt_answer(
        value, expected_request_id=snapshot["request_id"]
    )
    return _refresh_core(
        snapshot.get("engine"),
        runtime,
        snapshot,
        client=resolved,
        parsed=parsed,
    )


def refresh_reply(
    session: Session,
    receipt: str,
    *,
    client: ReceiptClient | None = None,
    runtime: Any = None,
) -> dict[str, Any]:
    """Point-read one submission by its receipt and refresh the local row.

    The read session is closed before network I/O; the returned data is then
    revalidated in a fresh explicit write transaction with runtime/archive/row
    identity and monotonic per-row epoch checks.
    """
    if not isinstance(receipt, str) or not receipt:
        raise _receipt_error(422, "FEEDBACK_INVALID", "缺失反馈回执")
    if len(receipt) > MAX_RECEIPT_CHARS:
        raise _receipt_error(422, "FEEDBACK_INVALID", "反馈回执不合法")
    return _short_read_and_refresh(
        session,
        runtime=runtime,
        receipt=receipt,
        client=client,
    )


feedback_history_router = APIRouter(prefix="/feedback", tags=["feedback"])


def delete_own_submissions(
    session: Session, *, client: ReceiptClient | None = None
) -> dict[str, int]:
    """Delete this machine's own online feedback, one private receipt at a time.

    Only the receipts stored in this machine's own history are used, so a teacher
    can remove exactly the submissions she submitted from here — including when
    she only ever used feedback and never linked a collaboration account.  A
    submission whose receipt this machine does not hold cannot be reached (there
    is no public id, name or contact lookup), so an old anonymous submission is
    left alone rather than guessed.  Each receipt is attempted independently: one
    failure (offline, already deleted, transient error) is counted and never
    blocks the others, and nothing is removed locally before the attempt.
    """
    resolved = client or create_receipt_client()
    receipts = [
        row.receipt
        for row in session.scalars(select(LocalFeedbackHistory)).all()
        if isinstance(row.receipt, str) and row.receipt
    ]
    deleted = 0
    failed = 0
    for receipt in receipts:
        try:
            resolved.delete(receipt)
            deleted += 1
        except Exception:  # noqa: BLE001 - one failure never blocks the rest
            failed += 1
    return {"submissions": deleted, "submissions_failed": failed}


def _session(request: Request) -> Session:
    """The runtime's writable session (avoids a router-module import cycle)."""
    return request.app.state.runtime.session()


@feedback_history_router.get("/history", response_model=LocalFeedbackHistoryOut)
def feedback_history(request: Request) -> LocalFeedbackHistoryOut:
    """The teacher's own submissions and last known replies (offline-safe)."""
    session = _session(request)
    try:
        return LocalFeedbackHistoryOut(
            items=[
                LocalFeedbackHistoryItem(**item)
                for item in list_local_feedback(session)
            ]
        )
    finally:
        session.close()


@feedback_history_router.post(
    "/history/{request_id}/refresh", response_model=LocalFeedbackHistoryItem
)
def feedback_history_refresh(
    request_id: str,
    request: Request,
    client: ReceiptClient = Depends(get_receipt_client),
) -> LocalFeedbackHistoryItem:
    """Refresh one submission's reply by presenting its private receipt."""
    runtime = request.app.state.runtime
    session = runtime.session()
    try:
        item = _short_read_and_refresh(
            session,
            runtime=runtime,
            request_id=request_id,
            expected_request_id=request_id,
            client=client,
        )
    except BaseException:
        try:
            session.close()
        except Exception:  # noqa: BLE001 - close after failed short read
            pass
        raise
    return LocalFeedbackHistoryItem(**item)
