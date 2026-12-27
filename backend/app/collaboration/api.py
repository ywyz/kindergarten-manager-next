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
import hmac

from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from .identity_preservation import (  # noqa: F401  (re-exported for tests)
    issue_grant,
    revoke_grant,
    verify_original_teacher,
)
from .legacy import (
    allocate_fresh_request_id,
    legacy_id_taken,
    lookup_legacy_receipt,
)
from .start_over import completed_receipt, start_over

router = APIRouter(prefix="/api/collaboration", tags=["collaboration"])
# The start-over receipt read must be reachable without the (now revoked)
# teacher session, so it is mounted on its own router.
start_over_router = APIRouter(prefix="/api/collaboration", tags=["collaboration"])


class IdentityGrantIn(BaseModel):
    """Custodian input for one preserved original authorization."""

    teacher_ref: str
    token: str
    key_version: str


def get_legacy_engine(request: Request, settings: CollaborationSettings):
    """Read-only engine for the preserved legacy source, built once."""

    if not settings.legacy_database_url:
        return None
    engine = getattr(request.app.state, "legacy_engine", None)
    if engine is None:
        engine = create_engine(settings.legacy_database_url, pool_pre_ping=True)
        request.app.state.legacy_engine = engine
    return engine


def get_identity_engine(request: Request, settings: CollaborationSettings):
    """Engine for the independent identity source, built once."""

    if not settings.identity_database_url:
        return None
    engine = getattr(request.app.state, "identity_engine", None)
    if engine is None:
        engine = create_engine(settings.identity_database_url, pool_pre_ping=True)
        request.app.state.identity_engine = engine
    return engine


def require_identity_admin(request: Request, settings: CollaborationSettings) -> None:
    """Only the custodian credential may issue or revoke grants."""

    presented = request.headers.get("X-KGM-Identity-Admin", "")
    if not settings.identity_admin_token or not hmac.compare_digest(
        presented, settings.identity_admin_token
    ):
        raise CollaborationError(403, "IDENTITY_ADMIN_REQUIRED", "身份保管员凭证无效")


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
    response: Response,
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
    legacy_engine = get_legacy_engine(request, settings)
    if request_id is not None and not verify_token:
        # An id without its single-purpose proof can never be proven
        # later: refuse before any write instead of storing an empty
        # digest that would violate the receipt constraint.
        raise CollaborationError(422, "START_OVER_VERIFY_REQUIRED", "缺少重新开始完成凭证")
    if request_id is None and verify_token:
        # No client id: the service allocates a fresh one.  The desktop
        # retains it before the reset is sent; allocation itself only reads.
        request_id = allocate_fresh_request_id(session, legacy_engine)
        response.headers["X-KGM-Start-Over-Request"] = str(request_id)
        # Allocation probed both sources on this session: clear the
        # auto-begun read transaction so the reset can open its own.
        session.rollback()
    elif request_id is not None and legacy_engine is not None and legacy_id_taken(
        legacy_engine, str(request_id)
    ):
        raise CollaborationError(
            409,
            "START_OVER_REQUEST_COLLISION",
            "该请求标识已存在于旧回执，请换新号",
        )
    verify_token = _start_over_verify_token(request)
    try:
        counts = start_over(
            session,
            principal,
            request_id=request_id,
            verify_hash=(
                digest_bearer_token(verify_token, settings.token_pepper)
                if verify_token
                else None
            ),
            protection=getattr(request.app.state, "garden_protection", None),
        )
    except IntegrityError:
        # Two concurrent claimants of one fresh id: exactly one reset runs
        # and the other answers 409 without touching any account.
        raise CollaborationError(
            409,
            "START_OVER_REQUEST_CONFLICT",
            "该重新开始请求标识正被并发使用",
        ) from None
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

@router.post("/me/start-over/request-id")
def allocate_start_over_request_id(
    request: Request,
    session: Session = Depends(get_session),
    settings: CollaborationSettings = Depends(get_settings),
    principal: TeacherPrincipal = Depends(get_principal),
) -> dict:
    """Allocate a fresh start-over request id before any write.

    The caller retains the returned id before the reset is sent; the
    allocation itself only reads the current and legacy sources and a
    collision rolls a new id without touching any account.
    """

    legacy_engine = get_legacy_engine(request, settings)
    request_id = allocate_fresh_request_id(session, legacy_engine)
    return {"request_id": request_id}


@router.post("/identity-grants", status_code=status.HTTP_201_CREATED)
def issue_identity_grant(
    request: Request,
    data: IdentityGrantIn,
    settings: CollaborationSettings = Depends(get_settings),
) -> dict:
    """Custodian issuance of one preserved original authorization."""

    require_identity_admin(request, settings)
    engine = get_identity_engine(request, settings)
    if engine is None:
        raise CollaborationError(
            404, "IDENTITY_SOURCE_DISABLED", "身份数据源未配置"
        )
    grant_id = issue_grant(
        engine,
        teacher_ref=data.teacher_ref,
        token=data.token,
        key_version=data.key_version,
        pepper=settings.identity_pepper,
    )
    return {"grant_id": grant_id}


@router.post("/identity-grants/{grant_id}/revoke")
def revoke_identity_grant(
    request: Request,
    grant_id: str,
    settings: CollaborationSettings = Depends(get_settings),
) -> dict:
    """Custodian-side revocation of one preserved authorization."""

    require_identity_admin(request, settings)
    engine = get_identity_engine(request, settings)
    if engine is None:
        raise CollaborationError(
            404, "IDENTITY_SOURCE_DISABLED", "身份数据源未配置"
        )
    return {"revoked": revoke_grant(engine, grant_id=grant_id)}
@start_over_router.get(
    "/legacy/start-over/{request_id}", response_model=None
)
def read_legacy_start_over_receipt(
    request: Request,
    request_id: UUID,
    settings: CollaborationSettings = Depends(get_settings),
) -> dict:
    """Read-only retained lookup behind the independent identity source.

    The collaboration account may already be reset away, so this read is
    not session-authenticated.  The person is verified server-side
    against the preserved original authorization, then every presented
    field (original version tag, request id, fingerprint, raw single-use
    proof) must match the stored row exactly.  Unknown, revoked, expired,
    wrong, impersonated, foreign or disabled all answer the same 404, no
    result is ever re-executed and the legacy source is never written.
    """

    legacy_engine = get_legacy_engine(request, settings)
    identity_engine = get_identity_engine(request, settings)
    fingerprint = request.headers.get("X-KGM-Start-Over-Fingerprint", "")
    verify_token = request.headers.get("X-KGM-Start-Over-Verify", "")
    key_version = request.headers.get("X-KGM-Start-Over-Key-Version", "")
    if (
        not legacy_engine
        or not identity_engine
        or not settings.legacy_key_version
        or key_version != settings.legacy_key_version
    ):
        raise CollaborationError(
            404, "START_OVER_NOT_FOUND", "没有找到该重新开始请求的完成记录"
        )
    verified = verify_original_teacher(
        identity_engine,
        credential=request.headers.get("X-KGM-Identity-Vault-Credential", ""),
        pepper=settings.identity_pepper,
    )
    if verified is None:
        raise CollaborationError(
            404, "START_OVER_NOT_FOUND", "没有找到该重新开始请求的完成记录"
        )
    # The independent authorization must carry exactly the service trusted
    # key version; any other version is refused without result or echo.
    if verified.get("key_version") != settings.legacy_key_version:
        raise CollaborationError(
            404, "START_OVER_NOT_FOUND", "没有找到该重新开始请求的完成记录"
        )
    counts = lookup_legacy_receipt(
        legacy_engine,
        teacher_ref=verified["teacher_ref"],
        request_id=str(request_id),
        request_fingerprint=fingerprint,
        verify_token=verify_token,
        key_version=key_version,
        token_pepper=settings.legacy_token_pepper,
    )
    if counts is None:
        raise CollaborationError(
            404, "START_OVER_NOT_FOUND", "没有找到该重新开始请求的完成记录"
        )
    # The legacy receipt may hold only a permitted subset of the five
    # counters: return exactly the stored legal subset, never padded.
    return {"request_id": str(request_id), **counts}