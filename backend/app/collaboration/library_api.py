"""Teacher and administrator routes for the school activity library.

The teacher base path is ``/api/collaboration/library/activities``; the local
desktop reaches it through the authenticated collaboration proxy.  Windows
filtering always uses the authenticated teacher's own school and the author
identity comes from that principal, never from the body.

The administrator withdrawal route reuses the existing admin cookie session and
its CSRF check.  ``AdminUser`` is a platform administrator in this codebase (it
already manages every school), so it may withdraw any library activity and the
withdrawal is recorded with the same immutable-history semantics as an author's.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from .admin_api import get_admin_csrf_principal
from .admin_service import AdminPrincipal
from .api import get_principal, get_session
from .library_schemas import (
    MAX_LIMIT,
    AutoShareIn,
    LibraryActivityDetailOut,
    LibraryActivityIn,
    LibraryActivityListOut,
    LibraryActivityUpdateIn,
    WithdrawOut,
)
from .library_service import (
    auto_share_daily_plan,
    get_activity,
    list_activities,
    publish_activity,
    update_activity,
    withdraw_activity,
)
from .security import TeacherPrincipal

router = APIRouter(prefix="/api/collaboration", tags=["collaboration-library"])

_BASE = "/library/activities"


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


@router.get(_BASE, response_model=LibraryActivityListOut)
def list_library_activities(
    response: Response,
    q: str | None = Query(default=None, max_length=100),
    age_band: str | None = Query(default=None),
    section_code: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0, le=100000),
    limit: int = Query(default=20, ge=1, le=MAX_LIMIT),
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> LibraryActivityListOut:
    _no_store(response)
    return LibraryActivityListOut.model_validate(
        list_activities(
            session,
            principal,
            q=q,
            age_band=age_band,
            section_code=section_code,
            offset=offset,
            limit=limit,
        )
    )


@router.get(_BASE + "/{activity_id}", response_model=LibraryActivityDetailOut)
def read_library_activity(
    activity_id: UUID,
    response: Response,
    version_no: int | None = Query(default=None, ge=1),
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> LibraryActivityDetailOut:
    _no_store(response)
    return LibraryActivityDetailOut.model_validate(
        get_activity(session, principal, activity_id, version_no=version_no)
    )


@router.post(_BASE, response_model=LibraryActivityDetailOut)
def publish_library_activity(
    data: LibraryActivityIn,
    response: Response,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> LibraryActivityDetailOut:
    _no_store(response)
    return LibraryActivityDetailOut.model_validate(
        publish_activity(session, principal, data.model_dump())
    )


@router.put(_BASE + "/{activity_id}", response_model=LibraryActivityDetailOut)
def update_library_activity(
    activity_id: UUID,
    data: LibraryActivityUpdateIn,
    response: Response,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> LibraryActivityDetailOut:
    _no_store(response)
    return LibraryActivityDetailOut.model_validate(
        update_activity(session, principal, activity_id, data.model_dump())
    )


@router.post(_BASE + "/{activity_id}/withdraw", response_model=WithdrawOut)
def withdraw_library_activity(
    activity_id: UUID,
    response: Response,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> WithdrawOut:
    _no_store(response)
    return WithdrawOut.model_validate(
        withdraw_activity(session, principal, activity_id)
    )


@router.post(_BASE + "/auto-share", response_model=LibraryActivityDetailOut)
def auto_share_library_activity(
    data: AutoShareIn,
    response: Response,
    session: Session = Depends(get_session),
    principal: TeacherPrincipal = Depends(get_principal),
) -> LibraryActivityDetailOut:
    """Idempotent auto-share of the teacher's own daily plan (see service).

    Same teacher + same plan is one stable activity: a repeated revision, or a
    newer revision with identical shared content, returns the existing activity
    without adding a version; an older revision never rolls the order back; a
    real content change appends exactly one version.  The author and school come
    from the authenticated principal only.
    """
    _no_store(response)
    payload = data.model_dump()
    return LibraryActivityDetailOut.model_validate(
        auto_share_daily_plan(
            session,
            principal,
            payload["plan_id"],
            payload["share_rev"],
            payload,
        )
    )


admin_router = APIRouter(prefix="/api/collaboration", tags=["collaboration-admin"])


@admin_router.post(
    "/admin/schools/{school_id}/library/activities/{activity_id}/withdraw",
    response_model=WithdrawOut,
)
def admin_withdraw_library_activity(
    school_id: UUID,
    activity_id: UUID,
    response: Response,
    session: Session = Depends(get_session),
    principal: AdminPrincipal = Depends(get_admin_csrf_principal),
) -> WithdrawOut:
    _no_store(response)
    return WithdrawOut.model_validate(
        withdraw_activity(
            session, principal, activity_id, school_id=school_id
        )
    )
