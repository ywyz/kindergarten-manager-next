"""P3.5 old-reset guard marker for isolated dedicated databases only.

The optional companion table ``garden_links`` is installed ONLY by
``migrations_collaboration/isolated/0016_garden_link.sql`` into a brand-new
dedicated isolated database.  It is not part of the frozen 0015 schema, not
scanned by the old mysql installer and never created by startup.  Without
the table the frozen 0015 reset contract applies unchanged.  The standalone
transaction functions below are the only writers for the synthetic marker;
this round has no unbind path and no HTTP route opens, links or clears a
garden association.
"""

from __future__ import annotations

import collections.abc
import re
import time
from typing import Any

from sqlalchemy import text

from .errors import CollaborationError
from .models import Teacher

GARDEN_LINKS_TABLE = "garden_links"
GARDEN_PROTECTED_INFO_KEY = "garden_protected_teachers"
_HEX32 = re.compile(r"[0-9a-f]{32}")


def _hex(value: Any) -> str:
    """Normalise a teacher id to the 32-char CHAR(32) ascii_bin form."""

    if hasattr(value, "hex"):
        return value.hex
    return str(value).replace("-", "").lower()


def table_exists(conn: Any) -> bool:
    """True when the optional isolated guard table is present.

    A probe error raises: an unreadable guard must never be read as
    permission to delete.
    """

    row = conn.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
            "AND TABLE_NAME = :name"
        ),
        {"name": GARDEN_LINKS_TABLE},
    )
    return int(row.scalar() or 0) > 0


def protected_teachers(session: Any) -> frozenset[str]:
    """Trusted server-side protection list from ``Session.info``.

    Never read from a request.  Entries are normalised to the 32-char
    lowercase hex teacher id.  A malformed or unreadable list raises so an
    unusable guard can never permit a reset.  Missing configuration yields
    the empty set and the frozen 0015 contract.
    """

    try:
        info = getattr(session, "info", None)
        if info is None:
            return frozenset()
        raw = info.get(GARDEN_PROTECTED_INFO_KEY)
    except Exception as exc:
        raise CollaborationError(
            409, "GARDEN_PROTECT_UNREADABLE", "关联保护清单不可读"
        ) from exc
    if raw is None:
        return frozenset()
    if (isinstance(raw, (str, bytes, bytearray))
            or isinstance(raw, collections.abc.Mapping)
            or not isinstance(raw, collections.abc.Iterable)):
        raise CollaborationError(
            409, "GARDEN_PROTECT_INVALID", "关联保护清单格式无效"
        )
    try:
        values = list(raw)
    except Exception as exc:
        raise CollaborationError(
            409, "GARDEN_PROTECT_INVALID", "关联保护清单格式无效"
        ) from exc
    normalized = set()
    for item in values:
        try:
            hexed = _hex(item)
        except Exception as exc:
            raise CollaborationError(
                409, "GARDEN_PROTECT_INVALID", "关联保护清单格式无效"
            ) from exc
        if not _HEX32.fullmatch(hexed):
            raise CollaborationError(
                409, "GARDEN_PROTECT_INVALID", "关联保护清单格式无效"
            )
        normalized.add(hexed)
    return frozenset(normalized)


def guard_not_linked(session: Any, teacher_id: Any, protection=None) -> None:
    """Refuse the old-client reset when the stable teacher is linked.

    Called inside the reset transaction after the Teacher row lock and the
    receipt claim match, before any destructive change.  With the joint
    P3-close ``protection`` the trusted cross-database decision decides.
    Without it the frozen 0015 contract applies; with the isolated table
    the marker row is locked and checked.  A linked teacher refuses with
    409 GARDEN_LINKED and no completion receipt; any probe failure
    propagates.
    """

    if protection is not None:
        protection.guard(session, teacher_id)
        return
    protected = protected_teachers(session)
    if _hex(teacher_id) in protected:
        raise CollaborationError(
            409, "GARDEN_LINKED", "该教师已关联园所身份，旧重置不删除"
        )
    if not table_exists(session):
        return
    row = session.execute(
        text("SELECT teacher_id FROM garden_links WHERE teacher_id = :t FOR UPDATE"),
        {"t": _hex(teacher_id)},
    ).first()
    if row is not None:
        raise CollaborationError(
            409,
            "GARDEN_LINKED",
            "该教师已关联园所身份，旧重置不删除",
        )


def garden_link_state(session: Any, teacher_id: Any) -> dict | None:
    """Read the synthetic association marker, if the table is installed."""

    if not table_exists(session):
        return None
    row = session.execute(
        text(
            "SELECT teacher_id, site, kindergarten, account, linked_at "
            "FROM garden_links WHERE teacher_id = :t"
        ),
        {"t": _hex(teacher_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def link_garden_teacher(
    session: Any,
    *,
    teacher_id: Any,
    school_id: Any,
    site: str,
    kindergarten: str,
    account: str,
) -> dict:
    """Write one synthetic association marker in its own transaction.

    Locks the stable Teacher row first (the same lock order the old reset
    takes), refuses a missing/deleted/forged teacher and refuses a repeat
    link.  The primary key and the foreign key to teachers(id) keep the
    marker constrained even under concurrent callers.
    """

    with session.begin():
        teacher = session.get(Teacher, teacher_id, with_for_update=True)
        if teacher is None or getattr(teacher, "deleted_at", None) is not None:
            raise CollaborationError(404, "TEACHER_NOT_FOUND", "没有找到该教师")
        if teacher.school_id != school_id:
            raise CollaborationError(404, "TEACHER_NOT_FOUND", "没有找到该教师")
        if not table_exists(session):
            raise CollaborationError(
                409, "GARDEN_LINKS_MISSING", "隔离库未安装关联标记表"
            )
        existing = session.execute(
            text(
                "SELECT teacher_id FROM garden_links "
                "WHERE teacher_id = :t FOR UPDATE"
            ),
            {"t": _hex(teacher_id)},
        ).first()
        if existing is not None:
            raise CollaborationError(
                409, "GARDEN_ALREADY_LINKED", "该教师已关联园所身份"
            )
        session.execute(
            text(
                "INSERT INTO garden_links "
                "(teacher_id, site, kindergarten, account, linked_at) "
                "VALUES (:t, :s, :k, :a, :at)"
            ),
            {
                "t": _hex(teacher_id),
                "s": site,
                "k": kindergarten,
                "a": account,
                "at": int(time.time() * 1000),
            },
        )
    return {
        "teacher_id": str(teacher_id),
        "site": site,
        "kindergarten": kindergarten,
        "account": account,
    }
