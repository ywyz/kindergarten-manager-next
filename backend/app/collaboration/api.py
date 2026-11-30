"""FastAPI routes for the independent online collaboration service."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from .config import CollaborationSettings
from .errors import CollaborationError, auth_required
from .schemas import (
    ClassmateOut,
    ClassOut,
    ClassSelectIn,
    ConfigConfirmIn,
    ConfigConfirmOut,
    ConfigCurrentOut,
    ConfigPreviewIn,
    ConfigPreviewOut,
    ConfigSaveIn,
    ConfigSaveOut,
    HealthOut,
    MembershipOut,
    OperationOut,
    StartOverOut,
    StartOverReceiptOut,
    TeacherOut,
    TokenRevokeOut,
)
from .security import TeacherPrincipal, authenticate, digest_bearer_token
from .service import (
    confirm_import,
    current_membership,
    get_me,
    get_own_config,
    leave_current_class,
    list_classmates,
    list_classes,
    preview_import,
    query_operation,
    revoke_own_tokens,
    save_config,
    select_class,
)
from .start_over import completed_receipt, start_over

router = APIRouter(prefix="/api/collaboration", tags=["collaboration"])
# The start-over receipt read must be reachable without the (now revoked)
# teacher session, so it is mounted on its own router.
start_over_router = APIRouter(prefix="/api/collaboration", tags=["collaboration"])


def get_settings(request: Request) -> CollaborationSettings:
    return request.app.state.collab_settings


def get_session(request: Request):
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


def get_principal(
    request: Request,
    session: Session = Depends(get_session),
    settings: CollaborationSettings = Depends(get_settings),
) -> TeacherPrincipal:
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        raise auth_required()
    token = authorization[7:].strip()
    if not token:
        raise auth_required()
    return authenticate(session, token, settings.token_pepper)


@router.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    # Liveness only: no database connection, identity or secret material.
    return HealthOut(status="ok", service="collaboration")


@router.get("/me", response_model=TeacherOut)
def me(
    principal: TeacherPrincipal = Depends(get_principal),
) -> TeacherOut:
    return get_me(principal)


@router.get("/classes", response_model=list[ClassOut])
def classes(
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> list[ClassOut]:
    return list_classes(session, principal)


@router.get("/me/class", response_model=MembershipOut | None)
def my_class(
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> MembershipOut | None:
    return current_membership(session, principal)


@router.put("/me/class", response_model=MembershipOut)
def set_my_class(
    data: ClassSelectIn,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> MembershipOut:
    return select_class(session, principal, data.class_id)


@router.delete("/me/class", status_code=status.HTTP_204_NO_CONTENT)
def leave_my_class(
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> Response:
    leave_current_class(session, principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/me/token/revoke", response_model=TokenRevokeOut)
def revoke_my_tokens(
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> TokenRevokeOut:
    """End this teacher's own online session (all of their bearer tokens).

    Only the authenticated teacher's tokens are revoked; no token value is read
    or returned.  The desktop calls this as part of "reset my data" so a stale
    local token can never keep acting on the collaboration service afterwards.
    """
    revoked = revoke_own_tokens(session, principal)
    return TokenRevokeOut(revoked=revoked)


@router.post("/me/start-over", response_model=StartOverOut)
def start_over_me(
    request: Request,
    session: Session = Depends(get_session),
    settings: CollaborationSettings = Depends(get_settings),
    principal: TeacherPrincipal = Depends(get_principal),
) -> StartOverOut:
    """Release this teacher's own links; keep shared content and other teachers.

    Revokes every token of the teacher, removes her class membership, her own
    game configuration and her own private request receipts, detaches her
    authorship of published library activities and shared weekly confirmations,
    and clears the auto-share key so the link cannot be recreated.  A teacher's
    own feedback is deleted separately through the private-receipt route.

    The request id and the single-purpose ``verify_token`` travel in headers, not
    the URL, so neither ends up in an access log.  Only a keyed digest of the
    token is stored, so completion can be proven later without any session.
    """
    request_id = _start_over_request_id(request)
    verify_token = _start_over_verify_token(request)
    counts = start_over(
        session,
        principal,
        request_id=request_id,
        verify_hash=(
            digest_bearer_token(verify_token, settings.token_pepper)
            if verify_token
            else None
        ),
    )
    return StartOverOut(**counts)


# Header names carry the private values so they never appear in a request line.
START_OVER_REQUEST_HEADER = "X-KGM-Start-Over-Request"
START_OVER_VERIFY_HEADER = "X-KGM-Start-Over-Verify"


def _start_over_request_id(request: Request) -> UUID | None:
    raw = request.headers.get(START_OVER_REQUEST_HEADER)
    if not raw:
        return None
    try:
        return UUID(raw)
    except (TypeError, ValueError):
        raise CollaborationError(
            422, "START_OVER_REQUEST_INVALID", "重新开始请求标识无效"
        ) from None


def _start_over_verify_token(request: Request) -> str | None:
    raw = request.headers.get(START_OVER_VERIFY_HEADER)
    return raw or None


@start_over_router.get(
    "/start-over/{request_id}", response_model=StartOverReceiptOut
)
def read_start_over_receipt(
    request_id: UUID,
    request: Request,
    session: Session = Depends(get_session),
    settings: CollaborationSettings = Depends(get_settings),
) -> StartOverReceiptOut:
    """Prove a start-over completed when its original response was lost.

    Deliberately **not** session-authenticated: the reset revoked every ordinary
    token, so a session check would always fail exactly when this is needed.  The
    single-purpose verification token (known only to the desktop that started the
    reset) is the credential; a wrong token, unknown request id or another
    teacher's receipt all answer the same 404.  The secret is read from the
    ``X-KGM-Start-Over-Verify`` header, never a query parameter, so it stays out
    of access logs.
    """
    verify_token = _start_over_verify_token(request)
    if not verify_token:
        raise CollaborationError(
            404, "START_OVER_NOT_FOUND", "没有找到该重新开始请求的完成记录"
        )
    counts = completed_receipt(
        session,
        request_id=request_id,
        verify_hash=digest_bearer_token(verify_token, settings.token_pepper),
    )
    if counts is None:
        raise CollaborationError(
            404, "START_OVER_NOT_FOUND", "没有找到该重新开始请求的完成记录"
        )
    return StartOverReceiptOut(request_id=request_id, **counts)


@router.get("/classmates", response_model=list[ClassmateOut])
def classmates(
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> list[ClassmateOut]:
    return list_classmates(session, principal)


@router.get("/game-config", response_model=ConfigCurrentOut)
def game_config(
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> ConfigCurrentOut:
    return get_own_config(session, principal)


@router.put("/game-config", response_model=ConfigSaveOut)
def save_game_config(
    data: ConfigSaveIn,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> ConfigSaveOut:
    return save_config(session, principal, data)


@router.post("/game-config/preview", response_model=ConfigPreviewOut)
def preview_game_config(
    data: ConfigPreviewIn,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
    settings: CollaborationSettings = Depends(get_settings),
) -> ConfigPreviewOut:
    return preview_import(session, principal, data, settings)


@router.post("/game-config/confirm", response_model=ConfigConfirmOut)
def confirm_game_config(
    data: ConfigConfirmIn,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
    settings: CollaborationSettings = Depends(get_settings),
) -> ConfigConfirmOut:
    return confirm_import(session, principal, data, settings)


@router.get(
    "/game-config/operations/{request_id}",
    response_model=OperationOut,
)
def game_config_operation(
    request_id: UUID,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> OperationOut:
    return query_operation(session, principal, request_id)
