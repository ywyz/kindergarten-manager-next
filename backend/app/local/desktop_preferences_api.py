"""Per-profile desktop UI preferences stored in the local SQLite archive.

These values are simple application settings, not business configuration, but
they must survive the same archive backup/restore path as the rest of the
teacher's data.  A JSON sidecar under the data root was outside the managed
database/assets contract, so a restore to a different root silently lost the
share, guide, autosave and sync choices.  This module therefore reads and
writes one row per profile in ``local_desktop_preferences`` (migration 0026).

The HTTP router is mounted under the already registered bounded todo router so
the shared local API entry module stays untouched.  Responses contain only the
preference values, never a path or profile id.
"""

from __future__ import annotations

import threading
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.local.api import get_session
from app.local.base import utc_now
from app.local.profile_service import require_context
from app.local.tx import begin_immediate, read_scope, rollback, storage_errors

AUTO_SAVE_OPTIONS = (0, 1, 5, 10, 15, 30)
TODO_SYNC_OPTIONS = (0, 5, 15, 30, 60)
_SAVE_LOCK = threading.Lock()


class DesktopPreferencesOut(BaseModel):
    autoSaveMinutes: int = 5
    todoSyncMinutes: int = 15
    firstRunGuideSeen: bool = False
    dailyShareChoice: str = "unset"
    showCompletedTodos: bool = False


class DesktopPreferencesIn(BaseModel):
    autoSaveMinutes: int | None = Field(default=None)
    todoSyncMinutes: int | None = Field(default=None)
    firstRunGuideSeen: bool | None = None
    dailyShareChoice: str | None = None
    showCompletedTodos: bool | None = None


DEFAULTS = DesktopPreferencesOut()
desktop_preferences_router = APIRouter(
    prefix="/desktop-preferences", tags=["desktop-preferences"]
)

_SELECT_PREFERENCES = text(
    """
    SELECT auto_save_minutes, todo_sync_minutes, first_run_guide_seen,
           daily_share_choice, show_completed_todos
      FROM local_desktop_preferences
     WHERE profile_id = :profile_id
    """
)
_UPSERT_PREFERENCES = text(
    """
    INSERT INTO local_desktop_preferences (
        profile_id, auto_save_minutes, todo_sync_minutes, first_run_guide_seen,
        daily_share_choice, show_completed_todos, updated_at
    ) VALUES (
        :profile_id, :auto_save_minutes, :todo_sync_minutes,
        :first_run_guide_seen, :daily_share_choice, :show_completed_todos,
        :updated_at
    )
    ON CONFLICT(profile_id) DO UPDATE SET
        auto_save_minutes = excluded.auto_save_minutes,
        todo_sync_minutes = excluded.todo_sync_minutes,
        first_run_guide_seen = excluded.first_run_guide_seen,
        daily_share_choice = excluded.daily_share_choice,
        show_completed_todos = excluded.show_completed_todos,
        updated_at = excluded.updated_at
    """
)


def _allowed_int(value: object, options: tuple[int, ...], fallback: int) -> int:
    return value if type(value) is int and value in options else fallback


def normalize_preferences(raw: object) -> DesktopPreferencesOut:
    value = raw if isinstance(raw, dict) else {}
    share = value.get("dailyShareChoice")
    return DesktopPreferencesOut(
        autoSaveMinutes=_allowed_int(
            value.get("autoSaveMinutes"),
            AUTO_SAVE_OPTIONS,
            DEFAULTS.autoSaveMinutes,
        ),
        todoSyncMinutes=_allowed_int(
            value.get("todoSyncMinutes"),
            TODO_SYNC_OPTIONS,
            DEFAULTS.todoSyncMinutes,
        ),
        firstRunGuideSeen=value.get("firstRunGuideSeen") is True,
        dailyShareChoice=(
            share if share in ("unset", "enabled", "disabled") else "unset"
        ),
        showCompletedTodos=value.get("showCompletedTodos") is True,
    )


def _row_preferences(row: Any) -> DesktopPreferencesOut:
    return normalize_preferences(
        {
            "autoSaveMinutes": row["auto_save_minutes"],
            "todoSyncMinutes": row["todo_sync_minutes"],
            "firstRunGuideSeen": bool(row["first_run_guide_seen"]),
            "dailyShareChoice": row["daily_share_choice"],
            "showCompletedTodos": bool(row["show_completed_todos"]),
        }
    )


def read_preferences(session: Session, profile_id: str) -> DesktopPreferencesOut:
    """Read the current row; callers hold a read transaction."""
    row = session.execute(
        _SELECT_PREFERENCES, {"profile_id": profile_id}
    ).mappings().first()
    return DEFAULTS.model_copy() if row is None else _row_preferences(row)


def write_preferences(
    session: Session, profile_id: str, value: DesktopPreferencesOut
) -> DesktopPreferencesOut:
    """Upsert the normalized row; callers own the write transaction."""
    normalized = normalize_preferences(value.model_dump())
    session.execute(
        _UPSERT_PREFERENCES,
        {
            "profile_id": profile_id,
            "auto_save_minutes": normalized.autoSaveMinutes,
            "todo_sync_minutes": normalized.todoSyncMinutes,
            "first_run_guide_seen": 1 if normalized.firstRunGuideSeen else 0,
            "daily_share_choice": normalized.dailyShareChoice,
            "show_completed_todos": 1 if normalized.showCompletedTodos else 0,
            "updated_at": utc_now(),
        },
    )
    return normalized


def _profile_id(session: Session) -> str:
    with read_scope(session):
        context = require_context(session, date.today())
        return context.profile.id


def _merge(
    current: DesktopPreferencesOut, data: DesktopPreferencesIn
) -> DesktopPreferencesOut:
    raw = current.model_dump()
    for key, value in data.model_dump(exclude_unset=True).items():
        if value is not None:
            raw[key] = value
    return normalize_preferences(raw)


@desktop_preferences_router.get("", response_model=DesktopPreferencesOut)
def get_desktop_preferences(session: Session = Depends(get_session)):
    with storage_errors():
        profile_id = _profile_id(session)
        with read_scope(session):
            return read_preferences(session, profile_id)


@desktop_preferences_router.put("", response_model=DesktopPreferencesOut)
def put_desktop_preferences(
    data: DesktopPreferencesIn,
    session: Session = Depends(get_session),
):
    with storage_errors():
        profile_id = _profile_id(session)
        with _SAVE_LOCK:
            begin_immediate(session)
            try:
                current = read_preferences(session, profile_id)
                saved = write_preferences(
                    session, profile_id, _merge(current, data)
                )
                session.commit()
                return saved
            except BaseException:
                rollback(session)
                raise
