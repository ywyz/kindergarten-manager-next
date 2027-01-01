"""Non-secret durable hint that this archive once linked online collaboration.

Only the local profile and the service-side school/teacher ids are stored; never
a bearer token, password, name or content.  It answers one question for a reset:
"did this archive ever use collaboration?", so a configured-but-not-connected
machine can ask the teacher to reconnect instead of silently leaving her
server-side data behind.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_TABLE = "local_collaboration_hint"


def _connect(db_path: str | Path) -> sqlite3.Connection | None:
    try:
        return sqlite3.connect(f"{Path(db_path).as_uri()}?mode=ro", uri=True)
    except (sqlite3.Error, ValueError, OSError):
        return None


def read_hint(db_path: str | Path) -> dict[str, Any] | None:
    """The stored link hint, or None when this archive never linked.

    A missing file/table/row all mean "no hint" — a purely local archive must
    keep behaving exactly as before.
    """
    connection = _connect(db_path)
    if connection is None:
        return None
    try:
        row = connection.execute(
            f"SELECT profile_id, school_id, teacher_id FROM {_TABLE} LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    if row is None:
        return None
    return {
        "profile_id": str(row[0]),
        "school_id": str(row[1]),
        "teacher_id": str(row[2]),
    }


def record_hint(
    db_path: str | Path, *, profile_id: str, school_id: str, teacher_id: str
) -> None:
    """Record the link after a successful connect/redeem (idempotent upsert).

    The raw sqlite3 connection is opened under the data root's file scope and
    uses an explicit BEGIN IMMEDIATE/COMMIT (or ROLLBACK).  A refused barrier or
    failed write leaves the hint untouched; failures are swallowed because the
    hint is an aid, never a requirement for using the application.
    """
    try:
        from app.local import backup_barrier

        path = Path(db_path).resolve()
        with backup_barrier.file_scope(path.parent):
            connection = sqlite3.connect(
                str(path), isolation_level=None, timeout=5.0
            )
            try:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    connection.execute(
                        f"DELETE FROM {_TABLE} WHERE profile_id = ?",
                        (profile_id,),
                    )
                    connection.execute(
                        f"INSERT INTO {_TABLE} "
                        "(profile_id, school_id, teacher_id, linked_at) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            profile_id,
                            school_id,
                            teacher_id,
                            datetime.now(timezone.utc)
                            .replace(tzinfo=None)
                            .isoformat(sep=" "),
                        ),
                    )
                    connection.commit()
                except sqlite3.Error:
                    try:
                        connection.rollback()
                    except sqlite3.Error:
                        pass
            finally:
                connection.close()
    except Exception:  # noqa: BLE001 - barrier or filesystem refusal
        return


__all__ = ["read_hint", "record_hint"]
