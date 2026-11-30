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
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.local.collaboration_proxy import _NoRedirect
from app.local.errors import LocalError
from app.local.feedback import (
    FEEDBACK_TIMEOUT_SECONDS,
    _resolve_feedback_origin,
)
from app.local.models import LocalFeedbackHistory
from app.local.base import utc_now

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


def freeze_intent(
    session: Session,
    *,
    request_id: str,
    receipt: str,
    frozen_body: str,
    content: str,
    contact: str | None,
    app_version: str | None,
    diagnostics_json: str | None = None,
) -> LocalFeedbackHistory:
    """Commit the pending intent (receipt + frozen body) BEFORE the send.

    This is the atomic pre-send write: the receipt and the exact body exist on
    disk before any network call, so a lost response or crash cannot mint a
    second receipt.  Re-freezing an existing intent keeps its original receipt
    and body (a retry must resend byte-identical content); the caller refuses
    a changed intent before reaching here.
    """
    existing = get_intent(session, request_id)
    now = utc_now()
    if existing is not None:
        return existing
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


def mark_confirmed(
    session: Session,
    request_id: str,
    *,
    server_submission_id: str,
    received_at: str,
) -> None:
    """Record a confirmed delivery (200 receipt) on the pending intent."""
    row = get_intent(session, request_id)
    if row is None:
        return
    row.delivery_state = "confirmed"
    row.server_submission_id = server_submission_id
    row.received_at = received_at
    row.last_error = None
    row.updated_at = utc_now()
    session.flush()


def mark_result_unknown(session: Session, request_id: str, code: str) -> None:
    """Record a send whose outcome is unknown; the receipt is still kept."""
    row = get_intent(session, request_id)
    if row is None:
        return
    row.delivery_state = "result_unknown"
    row.last_error = str(code or "FEEDBACK_UNKNOWN")[:80]
    row.updated_at = utc_now()
    session.flush()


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


def refresh_reply(
    session: Session, receipt: str, *, client: ReceiptClient | None = None
) -> dict[str, Any]:
    """Point-read one submission by its receipt and refresh the local row.

    The receipt is the only lookup key.  A successful authenticated read proves
    the server holds this submission, so a local intent left ``pending`` or
    ``result_unknown`` (e.g. a lost HTTP response) is reconciled to
    ``confirmed`` here.  The returned identifiers must match the local intent
    (same receipt, same request id, and — when the local row already knows it —
    the same server submission id); a mismatch is refused rather than written,
    so a successful read can never fabricate or reassign history for another
    submission.
    """
    if not isinstance(receipt, str) or not receipt:
        raise _receipt_error(
            422, "FEEDBACK_INVALID", "缺失反馈回执"
        )
    if len(receipt) > MAX_RECEIPT_CHARS:
        raise _receipt_error(
            422, "FEEDBACK_INVALID", "反馈回执不合法"
        )
    resolved = client or create_receipt_client()
    value = resolved.read(receipt)
    submission_id = value.get("submission_id")
    server_request_id = value.get("request_id")
    status = value.get("status")
    reply = value.get("admin_reply")
    replied_at = value.get("replied_at")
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
    row = session.scalars(
        select(LocalFeedbackHistory).where(
            LocalFeedbackHistory.receipt == receipt
        )
    ).one_or_none()
    if row is None:
        raise _receipt_error(
            404,
            "FEEDBACK_RECEIPT_INVALID",
            "本机没有该反馈的回执记录",
        )
    # Identity consistency: the authenticated receipt must resolve to exactly
    # this local intent.  A different request id, or a different server
    # submission id than the one already recorded, is a mismatch — refuse and
    # leave the stored row untouched.
    if server_request_id != row.request_id:
        raise _receipt_error(
            409,
            "FEEDBACK_RECEIPT_MISMATCH",
            "回执对应的反馈与本机记录不一致，未更新",
        )
    if (
        row.server_submission_id is not None
        and row.server_submission_id != submission_id
    ):
        raise _receipt_error(
            409,
            "FEEDBACK_RECEIPT_MISMATCH",
            "回执对应的反馈与本机记录不一致，未更新",
        )
    row.server_submission_id = submission_id
    row.status = status
    row.admin_reply = reply if isinstance(reply, str) and reply else None
    if isinstance(replied_at, str) and replied_at:
        try:
            row.replied_at = datetime.fromisoformat(replied_at)
        except ValueError:
            row.replied_at = None
    else:
        row.replied_at = None
    # The server answered this submission for our private receipt, so the
    # submission is definitely committed on the server: reconcile any
    # pending/result_unknown intent to confirmed and clear the transient error.
    if row.delivery_state != "confirmed":
        row.delivery_state = "confirmed"
        row.last_error = None
    row.updated_at = utc_now()
    session.commit()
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
    session = _session(request)
    try:
        row = session.scalars(
            select(LocalFeedbackHistory).where(
                LocalFeedbackHistory.request_id == request_id
            )
        ).one_or_none()
        if row is None:
            raise _receipt_error(
                404, "FEEDBACK_HISTORY_NOT_FOUND", "没有找到该反馈记录"
            )
        return LocalFeedbackHistoryItem(
            **refresh_reply(session, row.receipt, client=client)
        )
    finally:
        session.close()
