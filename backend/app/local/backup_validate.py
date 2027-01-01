"""Business-level validation for Format 1 backup snapshots.

Only local SQLite and managed files are inspected.  Validation is read-only
for the caller's live data; an old database is upgraded only in the isolated
copy supplied by the verifier.  The trusted schema is compared with a canonical
database built from the same Alembic revision, so a table that merely has the
same column names but no primary key, foreign key, CHECK or unique constraint
cannot pass.
"""

from __future__ import annotations

import copy
import hashlib
import itertools
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unicodedata
import urllib.parse
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from alembic import command

from app.local import backup_format, backup_fs, observation_assets
from app.local.errors import LocalError, LocalWeeklyInvalid
from app.local.migrate import alembic_config, head_revision
from app.local.sqlite import LOCAL_VERSION_TABLE

_CHUNK = 1024 * 1024
_DEVICE_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SNAPSHOT_ID = re.compile(r"^[0-9a-f]{32}$")
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SCHEMA_CACHE: dict[str, dict[str, Any]] = {}
_SCHEMA_LOCK = threading.Lock()


class BackupValidationError(LocalError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _connect_readonly(path: Path) -> sqlite3.Connection:
    """Open one backup database strictly read-only (never creates a file).

    Windows: a plain path fails past MAX_PATH inside the SQLite win32 VFS,
    and ``PRAGMA query_only`` alone would silently create an empty database
    when the file is missing.  The verified form is a URI-built
    ``file:`` URL over the Win32 extended-length path with ``mode=ro``
    (percent-encoding keeps ``#``/``%``/spaces and non-ASCII intact).
    Other platforms keep the historical ``Path.as_uri()`` form.
    """
    try:
        if os.name == "nt":
            extended_uri = "file:" + urllib.parse.quote(
                str(backup_fs.extended(path)), safe=""
            )
            connection = sqlite3.connect(
                f"{extended_uri}?mode=ro", uri=True
            )
        else:
            connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only=ON")
        return connection
    except (OSError, sqlite3.Error) as exc:
        raise BackupValidationError(
            "BACKUP_DB_UNREADABLE", "备份数据库无法读取"
        ) from exc


def _known_revisions() -> set[str]:
    config = alembic_config()
    from alembic.script import ScriptDirectory

    return {
        revision.revision
        for revision in ScriptDirectory.from_config(config).walk_revisions()
    }


def _revision_is_upgrade_target(target: str, source: str) -> bool:
    """True only when target is the source revision or its descendant."""
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(alembic_config())
    revisions = {revision.revision: revision for revision in script.walk_revisions()}
    current = revisions.get(target)
    while current is not None:
        if current.revision == source:
            return True
        down = current.down_revision
        if down is None or isinstance(down, tuple):
            return False
        current = revisions.get(down)
    return False


def _revision(connection: sqlite3.Connection) -> str | None:
    try:
        rows = connection.execute(
            f'SELECT version_num FROM "{LOCAL_VERSION_TABLE}"'
        ).fetchall()
    except sqlite3.Error:
        return None
    if len(rows) != 1 or not isinstance(rows[0][0], str) or not rows[0][0]:
        return None
    return rows[0][0]


def _normalize_sql(value: str | None) -> str:
    """Normalize formatting outside SQL quoted values, preserving semantics.

    SQLite stores the original ``CREATE`` text.  Case-folding or whitespace
    collapsing the whole text would make ``state <> 'active'`` equivalent to
    ``state <> 'ACTIVE'``; that changes a CHECK constraint.  This scanner
    therefore normalizes only unquoted text (keywords/identifiers) and keeps
    single-quoted strings, double-quoted identifiers, backtick identifiers and
    bracket identifiers byte-for-byte, including escapes and whitespace.
    """

    if not value:
        return ""
    output: list[str] = []
    index = 0
    length = len(value)
    pending_space = False
    while index < length:
        char = value[index]
        if char in ("'", '"', "`", "["):
            if pending_space and output and output[-1] != " ":
                output.append(" ")
            pending_space = False
            closing = "]" if char == "[" else char
            output.append(char)
            index += 1
            while index < length:
                current = value[index]
                output.append(current)
                if current == closing:
                    if index + 1 < length and value[index + 1] == closing:
                        output.append(value[index + 1])
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            continue
        if char.isspace():
            pending_space = True
            index += 1
            continue
        if pending_space and output and output[-1] != " ":
            output.append(" ")
        pending_space = False
        output.append(char.lower())
        index += 1
    result = "".join(output).strip()
    if result.endswith(";"):
        result = result[:-1].rstrip()
    return result


def _skip_sql_quoted(value: str, index: int) -> int | None:
    """Return the index after one quoted SQL token, or None if unclosed."""
    opener = value[index]
    closer = "]" if opener == "[" else opener
    index += 1
    while index < len(value):
        if value[index] == closer:
            if index + 1 < len(value) and value[index + 1] == closer:
                index += 2
                continue
            return index + 1
        index += 1
    return None


def _sql_code_indices(value: str) -> Iterator[int]:
    """Yield character indices outside quoted SQL tokens, in order.

    The scanner is shared by the outer-parenthesis and top-level-comma
    passes so both apply exactly the same quote/escape rules.  Any SQL comment
    makes this optional ordering normalization refuse the text; the caller
    then leaves the original SQL unchanged (fail closed).  This avoids
    assigning a comment to the wrong constraint during reordering.
    """
    index = 0
    while index < len(value):
        char = value[index]
        if char in ("'", '"', "`", "["):
            end = _skip_sql_quoted(value, index)
            if end is None:
                raise ValueError("unclosed SQL quote")
            index = end
            continue
        if value.startswith("--", index) or value.startswith("/*", index):
            raise ValueError("SQL comments are not normalized")
        yield index
        index += 1


def _table_body_bounds(value: str) -> tuple[int, int] | None:
    """Find the outer CREATE TABLE parentheses outside quotes/comments."""
    depth = 0
    body_start: int | None = None
    try:
        for index in _sql_code_indices(value):
            char = value[index]
            if char == "(":
                if depth == 0:
                    body_start = index + 1
                depth += 1
            elif char == ")":
                depth -= 1
                if depth < 0:
                    return None
                if depth == 0 and body_start is not None:
                    return body_start, index
    except ValueError:
        return None
    return None


def _split_table_items(body: str) -> list[str] | None:
    """Split a CREATE TABLE body on top-level commas, quote/comment aware."""
    items: list[str] = []
    start = 0
    depth = 0
    try:
        for index in _sql_code_indices(body):
            char = body[index]
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    return None
                depth -= 1
            elif char == "," and depth == 0:
                item = body[start:index].strip()
                if not item:
                    return None
                items.append(item)
                start = index + 1
    except ValueError:
        return None
    if depth != 0:
        return None
    item = body[start:].strip()
    if not item:
        return None
    items.append(item)
    return items


def _normalize_table_sql(table_name: str, value: str) -> str:
    """Order only the confirmed independent named table constraints.

    Migration 0012 uses ``batch_alter_table`` to rebuild
    ``local_listening_assets``.  SQLAlchemy can emit the same named table-level
    constraints in different orders on two standard migrations to the same
    revision.  The table-level named constraints are independent; their
    contents still must match exactly, and duplicate counts are preserved.
    Every other table and every column/PRAGMA/index/quote/comment stays
    byte-for-byte on the strict comparison path.  Any parse uncertainty leaves
    the original text unchanged (fail closed).
    """
    if table_name != "local_listening_assets" or not value:
        return value
    bounds = _table_body_bounds(value)
    if bounds is None:
        return value
    body_start, body_end = bounds
    items = _split_table_items(value[body_start:body_end])
    if items is None:
        return value
    columns: list[str] = []
    constraints: list[str] = []
    seen_constraint = False
    for item in items:
        token = item.split(None, 1)[0].casefold() if item else ""
        if token == "constraint":
            seen_constraint = True
            constraints.append(item)
            continue
        if token in ("primary", "unique", "check", "foreign"):
            # An unnamed table-level constraint cannot be safely reordered.
            return value
        if seen_constraint:
            # The verified table puts all columns before the named
            # constraints.  Do not silently move a column across them.
            return value
        columns.append(item)
    if len(constraints) < 2:
        return value
    ordered = columns + sorted(constraints)
    return (
        value[:body_start]
        + ", ".join(ordered)
        + value[body_end:]
    )


def _schema_snapshot(connection: sqlite3.Connection) -> dict[str, Any]:
    """Capture every user object plus its PRAGMA structure.

    SQLite stores the exact ``CREATE`` text it executed.  Normally the
    canonical and backup schemas at the same revision therefore have identical
    normalized text.  The one confirmed exception is the table rebuilt by
    migration 0012's batch alter: SQLAlchemy may emit its independent named
    table-level constraints in a different order.  ``_normalize_table_sql``
    orders only those named constraints on ``local_listening_assets``; column
    order/content, statement boundaries, comments, quotes, duplicate counts,
    every other table, and every PRAGMA/index remain strictly compared.  The
    PRAGMA view also catches a forged table whose text was copied but whose
    actual constraints differ, and makes missing PK/FK/CHECK/unique or a
    substituted column type visible.
    """

    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master"
    ).fetchall()
    tables: dict[str, str] = {}
    indexes: dict[str, str] = {}
    for kind, name, _table, sql in rows:
        lowered = str(name).casefold()
        if lowered == "sqlite_sequence" and kind == "table":
            # Only the two SQLite-internal object families this schema can
            # legitimately contain are skipped.  A trigger named
            # ``sqliteXprobe`` does not start with ``sqlite_``; an unknown
            # ``sqlite_evil`` object is rejected rather than hidden.
            continue
        if (
            lowered.startswith("sqlite_autoindex_")
            and kind == "index"
            and sql is None
        ):
            continue
        if lowered.startswith("sqlite_"):
            raise BackupValidationError(
                "BACKUP_DB_SCHEMA_UNTRUSTED", "备份数据库含未知内部对象"
            )
        if kind == "table":
            tables[name] = _normalize_table_sql(
                name, _normalize_sql(sql)
            )
        elif kind == "index":
            indexes[name] = _normalize_sql(sql)
        else:
            raise BackupValidationError(
                "BACKUP_DB_SCHEMA_UNTRUSTED", "备份数据库含未知对象类型"
            )
    result: dict[str, Any] = {"tables": {}, "indexes": indexes}
    for name, sql in tables.items():
        quoted = '"' + name.replace('"', '""') + '"'
        info = connection.execute(f"PRAGMA table_info({quoted})").fetchall()
        xinfo = connection.execute(f"PRAGMA table_xinfo({quoted})").fetchall()
        fks = connection.execute(f"PRAGMA foreign_key_list({quoted})").fetchall()
        index_rows = connection.execute(f"PRAGMA index_list({quoted})").fetchall()
        index_details: dict[str, Any] = {}
        for index_row in index_rows:
            index_name = index_row[1]
            if str(index_name).casefold().startswith("sqlite_autoindex_"):
                continue
            index_quoted = '"' + str(index_name).replace('"', '""') + '"'
            columns = connection.execute(
                f"PRAGMA index_info({index_quoted})"
            ).fetchall()
            index_details[str(index_name)] = (
                tuple(index_row),
                tuple(columns),
            )
        result["tables"][name] = {
            "sql": sql,
            "info": tuple(info),
            "xinfo": tuple(xinfo),
            "foreign_keys": tuple(sorted(fks)),
            "indexes": index_details,
        }
    return result


def _canonical_schema(revision: str, scratch_dir: Path | None) -> dict[str, Any]:
    with _SCHEMA_LOCK:
        cached = _SCHEMA_CACHE.get(revision)
        if cached is not None:
            return cached
        base = Path(tempfile.mkdtemp(prefix="kgm-schema-", dir=scratch_dir))
        db_path = base / "canonical.db"
        base_identity: tuple[int, int] | None = None
        try:
            info = os.stat(base)
            base_identity = (int(info.st_dev), int(info.st_ino))
            command.upgrade(alembic_config(db_path), revision)
            connection = _connect_readonly(db_path)
            try:
                snapshot = _schema_snapshot(connection)
            finally:
                connection.close()
        except BackupValidationError:
            raise
        except Exception as exc:  # noqa: BLE001 - canonical schema refusal
            raise BackupValidationError(
                "BACKUP_DB_SCHEMA_UNTRUSTED", "无法构建该版本的可信结构"
            ) from exc
        finally:
            active = sys.exc_info()[1]
            try:
                backup_fs.remove_tree(
                    base, expected_identity=base_identity
                )
            except Exception as cleanup:  # noqa: BLE001 - preserve primary
                if active is not None:
                    active.add_note(
                        f"canonical schema cleanup failed: {cleanup}"
                    )
                else:
                    raise
        _SCHEMA_CACHE[revision] = snapshot
        return snapshot


def _validate_schema(
    connection: sqlite3.Connection, revision: str, scratch_dir: Path | None
) -> None:
    actual = _schema_snapshot(connection)
    expected = _canonical_schema(revision, scratch_dir)
    if actual != expected:
        raise BackupValidationError(
            "BACKUP_DB_SCHEMA_UNTRUSTED", "备份数据库结构与可信版本不一致"
        )


def _ai_contracts(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        rows = connection.execute(
            "SELECT DISTINCT task_type, contract_version, default_revision "
            "FROM local_prompt_bundles "
            "ORDER BY task_type, contract_version, default_revision"
        ).fetchall()
    except sqlite3.Error as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库 AI 契约无法读取"
        ) from exc
    return [
        {
            "task_type": row[0],
            "contract_version": row[1],
            "default_revision": row[2],
        }
        for row in rows
    ]


def _file_hash(path: Path, *, limit: int, cancel=None) -> tuple[int, str]:
    try:
        with backup_fs.FileLease(path) as lease:
            if lease.size > limit:
                raise BackupValidationError(
                    "BACKUP_RESOURCE_INVALID", "备份资源超过上限"
                )
            hasher = hashlib.sha256()
            total = 0
            while True:
                if cancel is not None and cancel.is_set():
                    raise BackupValidationError("BACKUP_CANCELLED", "备份已取消")
                chunk = lease.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise BackupValidationError(
                        "BACKUP_RESOURCE_INVALID", "备份资源超过上限"
                    )
                hasher.update(chunk)
            if total != lease.size:
                raise BackupValidationError(
                    "BACKUP_RESOURCE_INVALID", "备份资源在读取期间发生变化"
                )
            return total, hasher.hexdigest()
    except BackupValidationError:
        raise
    except LocalError as exc:
        raise BackupValidationError(
            "BACKUP_RESOURCE_UNREADABLE", "备份资源无法读取"
        ) from exc
    except OSError as exc:
        raise BackupValidationError(
            "BACKUP_RESOURCE_UNREADABLE", "备份资源无法读取"
        ) from exc


def _count(connection: sqlite3.Connection, sql: str) -> int:
    try:
        row = connection.execute(sql).fetchone()
    except sqlite3.Error as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库业务校验无法执行"
        ) from exc
    return int(row[0] if row is not None else 0)


def _continuity_checks(connection: sqlite3.Connection) -> None:
    from app.local import continuity

    try:
        continuity.validate_continuity_connection(
            connection, require_table=False
        )
    except continuity.ContinuityStateError as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库连续性状态不一致"
        ) from exc
    except sqlite3.Error as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库连续性状态无法核对"
        ) from exc


def _continuity_point(connection: sqlite3.Connection) -> dict[str, Any]:
    """Read F/N and the archive determination from an already checked DB."""
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    profiles = connection.execute(
        "SELECT id FROM local_profile"
    ).fetchall()
    if len(profiles) > 1:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库档案数量异常"
        )
    profile_id = str(profiles[0][0]) if profiles else None
    if "local_continuity_state" not in tables:
        return {
            "state": "legacy_archive" if profiles else "legacy_empty",
            "has_profile": bool(profiles),
            "profile_id": profile_id,
            "lineage_id": None,
            "change_seq": None,
        }
    rows = connection.execute(
        "SELECT profile_id, lineage_id, change_seq "
        "FROM local_continuity_state"
    ).fetchall()
    if not profiles:
        return {
            "state": "empty",
            "has_profile": False,
            "profile_id": None,
            "lineage_id": None,
            "change_seq": None,
        }
    if len(rows) != 1:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库连续性状态缺失或重复"
        )
    return {
        "state": "archive",
        "has_profile": True,
        "profile_id": str(rows[0][0]),
        "lineage_id": str(rows[0][1]),
        "change_seq": int(rows[0][2]),
    }


def _snapshot_source_point(connection: sqlite3.Connection) -> dict[str, Any]:
    """Read the snapshot-specific direct-source declaration facts."""
    from app.local import continuity

    try:
        declaration = continuity.read_snapshot_source(connection)
    except continuity.ContinuityStateError as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库快照来源声明不一致"
        ) from exc
    except sqlite3.Error as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库快照来源声明无法核对"
        ) from exc
    return declaration.as_dict()


def inspect_continuity_state(db_path: Path) -> dict[str, Any]:
    """Read-only strict continuity point from one database file."""
    connection = _connect_readonly(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "local_continuity_state" in tables:
            _continuity_checks(connection)
        return _continuity_point(connection)
    finally:
        connection.close()


def _logical_checks(connection: sqlite3.Connection) -> None:
    checks = {
        "observation_current_draft": """
            SELECT COUNT(*) FROM local_observation_records r
            LEFT JOIN local_observation_drafts d ON d.observation_id = r.id
            WHERE d.observation_id IS NULL OR d.revision != r.current_draft_revision
        """,
        "observation_current_version": """
            SELECT COUNT(*) FROM local_observation_records r
            LEFT JOIN local_observation_versions v
              ON v.observation_id = r.id AND v.version = r.current_version
            WHERE r.current_version IS NOT NULL AND v.id IS NULL
        """,
        "draft_photo_asset": """
            SELECT COUNT(*) FROM local_observation_draft_photos p
            LEFT JOIN local_observation_assets a
              ON a.observation_id = p.observation_id AND a.id = p.asset_id
            WHERE a.id IS NULL
        """,
        "version_photo_asset": """
            SELECT COUNT(*) FROM local_observation_version_photos p
            LEFT JOIN local_observation_versions v
              ON v.observation_id = p.observation_id AND v.id = p.version_id
            LEFT JOIN local_observation_assets a
              ON a.observation_id = p.observation_id AND a.id = p.asset_id
            WHERE v.id IS NULL OR a.id IS NULL
        """,
        "ai_input_photo": """
            SELECT COUNT(*) FROM local_observation_ai_input_photos p
            LEFT JOIN local_ai_inputs i ON i.id = p.input_id
            LEFT JOIN local_observation_assets a
              ON a.observation_id = p.observation_id AND a.id = p.asset_id
            LEFT JOIN local_observation_asset_derivatives d
              ON d.observation_id = p.observation_id
             AND d.asset_id = p.asset_id AND d.id = p.derivative_id
            WHERE i.id IS NULL OR a.id IS NULL OR d.id IS NULL
        """,
        "daily_current_content": """
            SELECT COUNT(*) FROM local_daily_plans p
            LEFT JOIN local_daily_plan_contents c
              ON c.daily_plan_id = p.id AND c.id = p.current_content_id
             AND c.version = p.current_content_version
            WHERE c.id IS NULL
        """,
        "term_current_calendar": """
            SELECT COUNT(*) FROM local_terms t
            LEFT JOIN local_calendar_revisions r
              ON r.term_id = t.id AND r.id = t.current_calendar_revision_id
            WHERE r.id IS NULL
        """,
        "settings_current_class": """
            SELECT COUNT(*) FROM local_settings s
            LEFT JOIN local_classes c ON c.id = s.current_class_id
            WHERE c.id IS NULL
        """,
        "game_current_revision": """
            SELECT COUNT(*) FROM local_class_game_heads h
            LEFT JOIN local_class_game_revisions r
              ON r.class_id = h.class_id AND r.id = h.current_revision_id
            WHERE r.id IS NULL
        """,
        "prompt_current_revision": """
            SELECT COUNT(*) FROM local_personal_prompt_heads h
            LEFT JOIN local_personal_prompt_versions v
              ON v.profile_id = h.profile_id AND v.task_type = h.task_type
             AND v.revision = h.current_revision
            WHERE v.profile_id IS NULL
        """,
        "ai_current_config": """
            SELECT COUNT(*) FROM local_ai_state s
            LEFT JOIN local_ai_config_versions c
              ON c.profile_id = s.profile_id
             AND c.version = s.current_config_version
            WHERE s.current_config_version IS NOT NULL AND c.profile_id IS NULL
        """,
        "ai_blocked_config": """
            SELECT COUNT(*) FROM local_ai_state s
            LEFT JOIN local_ai_config_versions c
              ON c.profile_id = s.profile_id
             AND c.version = s.blocked_config_version
            WHERE s.blocked_config_version IS NOT NULL AND c.profile_id IS NULL
        """,
        "ai_task_execution": """
            SELECT COUNT(*) FROM local_ai_tasks t
            LEFT JOIN local_ai_executions e
              ON e.task_id = t.id AND e.id = t.current_execution_id
            WHERE t.current_execution_id IS NOT NULL AND e.id IS NULL
        """,
        "ai_execution_task": """
            SELECT COUNT(*) FROM local_ai_executions e
            LEFT JOIN local_ai_tasks t ON t.id = e.task_id
            WHERE t.id IS NULL
        """,
        "ai_candidate_execution": """
            SELECT COUNT(*) FROM local_ai_candidates c
            LEFT JOIN local_ai_executions e ON e.id = c.execution_id
            LEFT JOIN local_ai_tasks t ON t.id = c.task_id
            WHERE e.id IS NULL OR t.id IS NULL
        """,
        "ai_attempt_execution": """
            SELECT COUNT(*) FROM local_ai_attempts a
            LEFT JOIN local_ai_executions e ON e.id = a.execution_id
            WHERE e.id IS NULL
        """,
        "observation_restore_source": """
            SELECT COUNT(*) FROM local_observation_restores r
            LEFT JOIN local_observation_versions v
              ON v.observation_id = r.observation_id
             AND v.version = r.source_version
            WHERE v.id IS NULL
        """,
        "observation_restore_result": """
            SELECT COUNT(*) FROM local_observation_restores r
            LEFT JOIN local_observation_versions v
              ON v.observation_id = r.observation_id
             AND v.version = r.result_version
            WHERE v.id IS NULL
        """,
        "restore_preview_source": """
            SELECT COUNT(*) FROM local_observation_restore_previews p
            LEFT JOIN local_observation_versions v
              ON v.observation_id = p.observation_id
             AND v.version = p.source_version
            WHERE v.id IS NULL
        """,
        "export_token_snapshot": """
            SELECT COUNT(*) FROM local_observation_export_tokens t
            LEFT JOIN local_observation_export_snapshots s ON s.id = t.snapshot_id
            WHERE s.id IS NULL
        """,
        "export_attempt_snapshot": """
            SELECT COUNT(*) FROM local_observation_export_attempts a
            LEFT JOIN local_observation_export_snapshots s ON s.id = a.snapshot_id
            WHERE s.id IS NULL
        """,
        "listening_version_record": """
            SELECT COUNT(*) FROM local_listening_record_versions v
            LEFT JOIN local_listening_records r
              ON r.id = v.record_id AND r.profile_id = v.profile_id
            WHERE r.id IS NULL
        """,
        "curriculum_version_record": """
            SELECT COUNT(*) FROM local_curriculum_deliberation_versions v
            LEFT JOIN local_curriculum_deliberations d
              ON d.id = v.record_id AND d.profile_id = v.profile_id
            WHERE d.id IS NULL
        """,
    }
    for name, sql in checks.items():
        if _count(connection, sql):
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", f"备份数据库逻辑指针不一致：{name}"
            )
    order_checks = {
        "draft_photo_order": """
            SELECT COUNT(*) FROM (
              SELECT observation_id FROM local_observation_draft_photos
              GROUP BY observation_id
              HAVING MAX(sort_order) + 1 != COUNT(*)
            )
        """,
        "version_photo_order": """
            SELECT COUNT(*) FROM (
              SELECT version_id FROM local_observation_version_photos
              GROUP BY version_id
              HAVING MAX(sort_order) + 1 != COUNT(*)
            )
        """,
        "ai_input_photo_order": """
            SELECT COUNT(*) FROM (
              SELECT input_id FROM local_observation_ai_input_photos
              GROUP BY input_id
              HAVING MAX(sort_order) + 1 != COUNT(*)
            )
        """,
    }
    for name, sql in order_checks.items():
        if _count(connection, sql):
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", f"备份数据库照片顺序不一致：{name}"
            )


_WEEKLY_MAX_CONTENT_BYTES = 1_048_576


def _weekly_canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _weekly_hash(value: Any) -> str:
    return hashlib.sha256(_weekly_canonical(value).encode("utf-8")).hexdigest()


def _weekly_input_game_scope(
    connection: sqlite3.Connection, input_id: Any, *, label: str
) -> str | None:
    """Read the candidate input's frozen game scope; never infer it from text."""
    row = connection.execute(
        "SELECT dependencies_json FROM local_ai_inputs WHERE id=?", (input_id,)
    ).fetchone()
    _weekly_require(row is not None, f"{label} input")
    dependencies = _weekly_json(row[0], f"{label} dependencies")
    _weekly_require(isinstance(dependencies, dict), f"{label} dependencies")
    scope = dependencies.get("_game_scope")
    if scope is None:
        return None
    from app.local import weekly_ai_contracts

    _weekly_require(isinstance(scope, str), f"{label} game_scope")
    _weekly_require(scope in weekly_ai_contracts.GAME_SCOPES,
                    f"{label} game_scope")
    return scope


def _weekly_target_digest(
    content: Mapping[str, Any], target: str, game_scope: str | None
) -> str:
    from app.local import weekly_ai_inputs

    if target == "games" and game_scope is not None:
        return weekly_ai_inputs.game_scope_target_hash(content, game_scope)
    return weekly_ai_inputs.target_hash(content, target)


def _weekly_scoped_edited_value(
    candidate_value: Mapping[str, Any],
    provenance: dict,
    origin_content: Mapping[str, Any],
    game_scope: str,
) -> dict | None:
    """Rebuild only the legal teacher-edited scoped fields from the origin draft.

    ``provenance.adopted_value`` remains the original candidate.  The resulting
    draft may differ only in the documented editable fields; source identity,
    basis handles, AI item ids and every sibling scope stay byte-identical.
    """
    from app.local import weekly_ai_adoption

    adopted = provenance.get("adopted_value")
    _weekly_require(isinstance(adopted, dict), "weekly scoped adopted value")
    if game_scope == "focus_area":
        original = adopted.get("focus_area")
        current = origin_content.get("focus_area")
        fields = weekly_ai_adoption._FOCUS_EDIT_FIELDS
    else:
        original = (adopted.get("outdoor_game_slots") or {}).get(game_scope)
        current = (origin_content.get("outdoor_game_slots") or {}).get(game_scope)
        fields = weekly_ai_adoption._GAME_SLOT_EDIT_FIELDS
    # A scoped candidate may legally keep this item absent and the teacher may
    # explicitly adopt that empty slot.  Both sides absent is exact, not an edit.
    if original is None and current is None:
        return None
    _weekly_require(
        isinstance(original, dict) and isinstance(current, dict),
        "weekly scoped adopted value",
    )
    _weekly_require(set(original) == set(current),
                    "weekly scoped adopted value keys")
    editable = set(fields)
    for key in set(original) - editable:
        _weekly_require(
            original[key] == current[key],
            f"weekly scoped immutable {game_scope}.{key}",
        )
    changed = {
        key: current[key]
        for key in editable
        if current.get(key) != original.get(key)
    }
    if not changed:
        return None
    edit = (
        {"focus_area": changed}
        if game_scope == "focus_area"
        else {"outdoor_game_slots": {game_scope: changed}}
    )
    try:
        return weekly_ai_adoption._apply_candidate_edit(
            "games", candidate_value, edit
        )
    except Exception as exc:  # noqa: BLE001 - pure field/text refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID",
            "备份数据库周计划采用编辑无法重建",
        ) from exc


def _weekly_full_games_edited_value(
    candidate_value: Mapping[str, Any],
    provenance: dict,
    origin_content: Mapping[str, Any],
) -> dict | None:
    """Rebuild only legal full-adoption candidate edits from the origin draft."""
    from app.local import weekly_ai_adoption

    adopted = provenance.get("adopted_value")
    _weekly_require(isinstance(adopted, dict), "weekly games adopted value")
    original_slots = adopted.get("outdoor_game_slots")
    current_slots = origin_content.get("outdoor_game_slots")
    _weekly_require(
        isinstance(original_slots, dict) and isinstance(current_slots, dict),
        "weekly games adopted value",
    )
    edit_slots: dict[str, dict] = {}
    slot_editable = set(weekly_ai_adoption._GAME_SLOT_EDIT_FIELDS)
    for slot_key in ("collective_1", "collective_2", "free_choice_1"):
        original = original_slots.get(slot_key)
        current = current_slots.get(slot_key)
        if original is None and current is None:
            continue
        _weekly_require(
            isinstance(original, dict) and isinstance(current, dict),
            "weekly games adopted value",
        )
        _weekly_require(
            set(original) == set(current),
            "weekly games adopted value keys",
        )
        for field in set(original) - slot_editable:
            _weekly_require(
                original[field] == current[field],
                f"weekly games immutable {slot_key}.{field}",
            )
        changed = {
            field: current[field]
            for field in slot_editable
            if current.get(field) != original.get(field)
        }
        if changed:
            edit_slots[slot_key] = changed
    original_focus = adopted.get("focus_area")
    current_focus = origin_content.get("focus_area")
    edit_focus: dict[str, Any] = {}
    if original_focus is not None or current_focus is not None:
        _weekly_require(
            isinstance(original_focus, dict)
            and isinstance(current_focus, dict),
            "weekly games adopted focus value",
        )
        _weekly_require(
            set(original_focus) == set(current_focus),
            "weekly games adopted focus keys",
        )
        focus_editable = set(weekly_ai_adoption._FOCUS_EDIT_FIELDS)
        for field in set(original_focus) - focus_editable:
            _weekly_require(
                original_focus[field] == current_focus[field],
                f"weekly games focus immutable {field}",
            )
        edit_focus = {
            field: current_focus[field]
            for field in focus_editable
            if current_focus.get(field) != original_focus.get(field)
        }
    if not edit_slots and not edit_focus:
        return None
    edit: dict[str, Any] = {}
    if edit_slots:
        edit["outdoor_game_slots"] = edit_slots
    if edit_focus:
        edit["focus_area"] = edit_focus
    try:
        return weekly_ai_adoption._apply_candidate_edit(
            "games", candidate_value, edit
        )
    except Exception as exc:  # noqa: BLE001 - pure field/text refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID",
            "备份数据库周计划采用编辑无法重建",
        ) from exc


def _weekly_column_edited_value(
    target: str,
    candidate_value: Mapping[str, Any],
    provenance: Mapping[str, Any],
    origin_content: Mapping[str, Any],
) -> dict | None:
    """Rebuild one legal adoption-time weekly-column edit from the origin draft."""
    from app.local import weekly_ai_adoption, weekly_plan_content

    _weekly_require(
        target in weekly_plan_content.WEEKLY_COLUMN_KEYS,
        "weekly column target",
    )
    adopted = provenance.get("adopted_value")
    _weekly_require(isinstance(adopted, dict), "weekly column adopted value")
    _weekly_require(set(adopted) == {"text"}, "weekly column adopted value keys")
    original_text = adopted.get("text")
    _weekly_require(
        isinstance(original_text, str) and bool(original_text.strip()),
        "weekly column adopted value",
    )
    _weekly_require(
        isinstance(candidate_value, Mapping)
        and set(candidate_value) == {"text"}
        and candidate_value.get("text") == original_text,
        "weekly column original candidate",
    )
    columns = origin_content.get("weekly_columns")
    _weekly_require(isinstance(columns, Mapping), "weekly column origin")
    edited_text = columns.get(target)
    _weekly_require(
        isinstance(edited_text, str) and bool(edited_text.strip()),
        "weekly column origin value",
    )
    if edited_text == original_text:
        return None
    try:
        return weekly_ai_adoption._apply_candidate_edit(
            target, candidate_value, {"text": edited_text}
        )
    except Exception as exc:  # noqa: BLE001 - pure field/text refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID",
            "备份数据库周计划采用编辑无法重建",
        ) from exc


def _weekly_split_material_item_texts(
    text: str, count: int
) -> list[str] | None:
    """Split joined materials text into at most ``count`` legal edits.

    The edit contract joins the per-item texts with one newline and bounds each
    item to 1..300 non-blank characters; an item text itself may contain
    newlines.  Only that bounded state space (at most 100 items / 300 chars each
    / 20000 chars total) is checked with memoized feasibility; no combination of
    edits or unbounded search is enumerated.
    """
    from app.local import weekly_ai_contracts

    max_len = weekly_ai_contracts.MAX_MATERIAL_ITEM_TEXT
    total = len(text)
    if "\x00" in text or count > weekly_ai_contracts.MAX_MATERIAL_ITEMS:
        return None
    if total > weekly_ai_contracts.MAX_MATERIAL_SYNTHESIS:
        return None
    if count < 1 or total < count + (count - 1):
        return None
    if total > max_len * count + (count - 1):
        return None
    non_space = [0] * (total + 1)
    for index, char in enumerate(text):
        non_space[index + 1] = non_space[index] + (
            0 if char.isspace() else 1
        )

    @lru_cache(maxsize=None)
    def feasible(item_index: int, start: int) -> bool:
        remaining = count - item_index
        rest = total - start
        if remaining == 0:
            return rest == 0
        if rest < remaining + (remaining - 1):
            return False
        if rest > max_len * remaining + (remaining - 1):
            return False
        if remaining == 1:
            return (
                1 <= total - start <= max_len
                and non_space[total] > non_space[start]
            )
        following = remaining - 1
        min_next = 2 * following - 1
        max_next = max_len * following + (following - 1)
        first_end = max(start + 1, total - 1 - max_next)
        last_end = min(start + max_len, total - 1 - min_next)
        for end in range(first_end, last_end + 1):
            if (
                text[end] == "\n"
                and non_space[end] > non_space[start]
                and feasible(item_index + 1, end + 1)
            ):
                return True
        return False

    if not feasible(0, 0):
        return None
    parts: list[str] = []
    start = 0
    for item_index in range(count):
        remaining = count - item_index
        if remaining == 1:
            end = total
        else:
            following = remaining - 1
            min_next = 2 * following - 1
            max_next = max_len * following + (following - 1)
            first_end = max(start + 1, total - 1 - max_next)
            last_end = min(start + max_len, total - 1 - min_next)
            end = next(
                candidate_end
                for candidate_end in range(first_end, last_end + 1)
                if text[candidate_end] == "\n"
                and non_space[candidate_end] > non_space[start]
                and feasible(item_index + 1, candidate_end + 1)
            )
        parts.append(text[start:end])
        start = end + 1
    return parts


def _weekly_materials_edited_value(
    candidate_value: Mapping[str, Any],
    provenance: Mapping[str, Any],
    origin_content: Mapping[str, Any],
) -> dict | None:
    """Rebuild one legal adoption-time materials edit from the origin draft."""
    from app.local import weekly_ai_adoption, weekly_materials

    _weekly_require(
        isinstance(candidate_value, Mapping)
        and set(candidate_value) == {"items"},
        "weekly materials original candidate",
    )
    raw_items = candidate_value.get("items")
    original_items = provenance.get("items")
    original_text = provenance.get("original_text")
    _weekly_require(
        isinstance(raw_items, list)
        and isinstance(original_items, list)
        and len(raw_items) == len(original_items),
        "weekly materials original candidate",
    )
    _weekly_require(
        isinstance(original_text, str),
        "weekly materials original provenance",
    )
    try:
        expected_original_text = weekly_materials.synthesize_materials_text(
            original_items
        )
    except Exception as exc:  # noqa: BLE001 - pure item/provenance refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID",
            "备份数据库材料原始采用内容不合法",
        ) from exc
    _weekly_require(
        expected_original_text == original_text,
        "weekly materials original text",
    )
    materials = origin_content.get("materials")
    _weekly_require(isinstance(materials, str), "weekly materials origin text")
    if materials == original_text:
        return None
    pieces = _weekly_split_material_item_texts(materials, len(raw_items))
    _weekly_require(pieces is not None, "weekly materials edited text")
    edit = {"items": [{"text": piece} for piece in pieces]}
    try:
        edited_value = weekly_ai_adoption._apply_candidate_edit(
            "materials", candidate_value, edit
        )
    except Exception as exc:  # noqa: BLE001 - pure field/text refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID",
            "备份数据库周计划采用编辑无法重建",
        ) from exc
    _weekly_require(
        isinstance(edited_value, Mapping)
        and set(edited_value) == {"items"},
        "weekly materials edited candidate",
    )
    return edited_value


def _weekly_json(value: Any, label: str) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (ValueError, UnicodeDecodeError) as exc:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", f"备份数据库周计划 JSON 损坏：{label}"
            ) from exc
    return value


def _weekly_require(condition: bool, label: str) -> None:
    if not condition:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", f"备份数据库周计划校验失败：{label}"
        )


def _weekly_content(
    value: Any, expected_hash: str, schema_version: int, label: str
) -> dict:
    from app.local import weekly_plan_content

    content = _weekly_json(value, label)
    try:
        content = weekly_plan_content.validate_content(
            content, expected_schema=schema_version
        )
        actual = weekly_plan_content.content_hash(content)
    except weekly_plan_content.WeeklyContentError as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID",
            f"备份数据库周计划内容不合法：{label}",
        ) from exc
    _weekly_require(actual == expected_hash, f"{label} content hash")
    _weekly_require(
        type(content.get("schema_version")) is int
        and content["schema_version"] == schema_version,
        f"{label} schema version",
    )
    _weekly_require(
        len(_weekly_canonical(content).encode("utf-8"))
        <= _WEEKLY_MAX_CONTENT_BYTES,
        f"{label} size",
    )
    return content


def _daily_contents(connection: sqlite3.Connection) -> dict[tuple[str, str], dict]:
    from app.services.daily_plan_content import (
        ContentValidationError,
        parse_adopted_content,
    )

    result: dict[tuple[str, str], dict] = {}
    rows = connection.execute(
        "SELECT c.daily_plan_id, c.id, c.version, c.adopted_content, "
        "p.creator_id, p.class_id, p.term_id, p.plan_date, p.deleted_at "
        "FROM local_daily_plan_contents c "
        "JOIN local_daily_plans p ON p.id = c.daily_plan_id"
    ).fetchall()
    for row in rows:
        try:
            adopted = parse_adopted_content(
                _weekly_json(row[3], f"daily content {row[1]}")
            ).model_dump(exclude_none=True)
        except (ContentValidationError, ValueError, TypeError) as exc:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "备份数据库日计划内容损坏"
            ) from exc
        result[(row[0], row[1])] = {
            "version": row[2],
            "adopted": adopted,
            "hash": _weekly_hash(adopted),
            "profile_id": row[4],
            "class_id": row[5],
            "term_id": row[6],
            "plan_date": row[7],
        }
    return result


def _weekly_source_row(
    daily_contents: dict[tuple[str, str], dict],
    source: dict,
    *,
    plan: dict,
    day_date: str,
    label: str,
    check_text: bool,
) -> dict:
    row = daily_contents.get(
        (source.get("daily_plan_id"), source.get("content_id"))
    )
    _weekly_require(row is not None, f"{label} missing daily content")
    _weekly_require(row["version"] == source.get("content_version"), label)
    _weekly_require(row["hash"] == source.get("content_hash"), label)
    _weekly_require(
        row["profile_id"] == plan["profile_id"]
        and row["class_id"] == plan["class_id"]
        and row["term_id"] == plan["term_id"]
        and row["plan_date"] == day_date,
        f"{label} daily ownership/date",
    )
    adopted = row["adopted"]
    if check_text:
        from app.local import weekly_plan_sources

        talk = adopted.get("morning_talk") or {}
        activity = adopted.get("group_activity") or {}
        actual_theme = activity.get("theme") or ""
        projected_theme = (
            weekly_plan_sources.activity_title_for_week(actual_theme) or ""
        )
        # The stored weekly source may be the original daily title (old drafts)
        # or its legitimate age-class-stripped projection (current drafts).
        _weekly_require(
            (source.get("morning_talk_topic") or "") == (talk.get("topic") or "")
            and (source.get("group_activity_theme") or "")
            in {actual_theme, projected_theme},
            f"{label} deterministic text",
        )
    return adopted


def _weekly_game_name(group: dict, game_id: str) -> str | None:
    for game in group.get("games") or []:
        if game.get("game_id") == game_id:
            return game.get("name")
    return None


def _weekly_slot_source_date(
    slot: dict,
    daily_contents: dict[tuple[str, str], dict],
    week_dates: set[str],
) -> str | None:
    row = daily_contents.get(
        (slot.get("daily_plan_id"), slot.get("content_id"))
    )
    if row is None:
        return None
    day = row["plan_date"]
    return day if day in week_dates else None


def _weekly_free_choice_objective_evidence(
    content: dict, slot: dict, group: dict
) -> bool:
    """Trust only the documented scoped free-choice objective repair path.

    A daily-plan self-choice slot may legitimately differ from its daily group
    objective only when the daily group had fewer than three points and a real
    scoped ``free_choice_1`` adoption receipt proves the objective was
    generated/supplemented while keeping the exact daily source identity,
    name and guidance.  The complete candidate/input/execution chain is still
    verified later by ``_weekly_ai_provenance``; this gate never accepts a
    bend in identity, name, guidance or a three-point overwrite.
    """
    from app.local import weekly_plan_content

    if content.get("schema_version") != weekly_plan_content.SCHEMA2_VERSION:
        return False
    if slot.get("source_kind") != "daily_plan":
        return False
    provenance_map = (content.get("ai_provenance") or {}).get(
        weekly_plan_content.SCOPED_GAMES_PROVENANCE_KEY
    )
    if not isinstance(provenance_map, dict):
        return False
    provenance = provenance_map.get("free_choice_1")
    if not isinstance(provenance, dict):
        return False
    adopted = provenance.get("adopted_value")
    if not isinstance(adopted, dict):
        return False
    adopted_slots = adopted.get("outdoor_game_slots")
    if not isinstance(adopted_slots, dict) or set(adopted_slots) != {
        "free_choice_1"
    }:
        return False
    adopted_slot = adopted_slots.get("free_choice_1")
    if not isinstance(adopted_slot, dict):
        return False
    if adopted_slot.get("source_kind") != "daily_plan":
        return False
    for field in (
        "daily_plan_id",
        "content_id",
        "content_version",
        "content_hash",
        "section",
        "group_id",
        "game_id",
    ):
        if adopted_slot.get(field) != slot.get(field):
            return False
    source_name = _weekly_game_name(group, slot.get("game_id"))
    if source_name is None:
        return False
    source_texts = {
        "name": source_name,
        "guidance_points": group.get("guidance_points") or "",
        "focus_guidance": group.get("focus_guidance") or "",
    }
    for field, source_text in source_texts.items():
        if (adopted_slot.get(field) or "") != source_text:
            return False
        if (slot.get(field) or "") != source_text:
            return False
    adopted_objective = adopted_slot.get("shared_objectives")
    slot_objective = slot.get("shared_objectives")
    if not isinstance(adopted_objective, str) or not adopted_objective.strip():
        return False
    if not isinstance(slot_objective, str) or not slot_objective.strip():
        return False
    group_objective = group.get("shared_objectives") or ""
    group_points = weekly_plan_content.parse_free_choice_objective_points(
        group_objective
    )
    if len(group_points) >= 3:
        return False
    adopted_points = weekly_plan_content.parse_free_choice_objective_points(
        adopted_objective
    )
    if not adopted_points:
        return False
    if group_points:
        group_keys = [
            weekly_plan_content._objective_point_key(point)
            for point in group_points
        ]
        adopted_keys = [
            weekly_plan_content._objective_point_key(point)
            for point in adopted_points
        ]
        if len(adopted_points) != 3:
            return False
        if adopted_keys[: len(group_keys)] != group_keys:
            return False
    expected_edited = slot_objective != adopted_objective
    if provenance.get("manual_edited") is not expected_edited:
        return False
    return True


_WEEKLY_SLOT_TEXT_FIELDS = (
    "name",
    "shared_objectives",
    "guidance_points",
    "focus_guidance",
)
_WEEKLY_FOCUS_TEXT_FIELDS = (
    "context_kind",
    "area",
    "name",
    "objectives",
    "guidance",
    "support_strategy",
)
_WEEKLY_SLOT_OPTIONAL_FIELDS = frozenset(
    {"shared_objectives", "guidance_points", "focus_guidance"}
)
_WEEKLY_FOCUS_OPTIONAL_FIELDS = frozenset(
    {"area", "objectives", "guidance", "support_strategy"}
)
_WEEKLY_SLOT_IDENTITY_FIELDS = (
    "source_kind",
    "manual_item_id",
    "daily_plan_id",
    "content_id",
    "content_version",
    "content_hash",
    "section",
    "group_id",
    "game_id",
)
_WEEKLY_FOCUS_IDENTITY_FIELDS = _WEEKLY_SLOT_IDENTITY_FIELDS
_WEEKLY_AI_IDENTITY_FIELDS = (
    "source_kind",
    "ai_item_id",
    "candidate_id",
    "input_id",
    "basis_keys",
)
# Explicit bounded search for reverse-reconstructing a save request patch.
_WEEKLY_SAVE_PATCH_LIMIT = 512


def _weekly_week_dates(plan: dict) -> set[str]:
    anchor = date.fromisoformat(plan["anchor"])
    return {
        (anchor + timedelta(days=offset)).isoformat()
        for offset in range(7)
    }


def _weekly_same_optional_text(left: Any, right: Any) -> bool:
    return (left or "") == (right or "")


def _weekly_diff_daily_item(
    item: dict, daily_item: dict, *, focus: bool
) -> set[str]:
    fields = (
        _WEEKLY_FOCUS_TEXT_FIELDS if focus else _WEEKLY_SLOT_TEXT_FIELDS
    )
    optional = (
        _WEEKLY_FOCUS_OPTIONAL_FIELDS
        if focus
        else _WEEKLY_SLOT_OPTIONAL_FIELDS
    )
    changed: set[str] = set()
    for field in fields:
        left = item.get(field)
        right = daily_item.get(field)
        if field in optional:
            if not _weekly_same_optional_text(left, right):
                changed.add(field)
        elif left != right:
            changed.add(field)
    return changed


def _weekly_daily_item_from_adopted(
    adopted: dict,
    source: Mapping[str, Any],
    *,
    slot_key: str | None,
    label: str,
) -> tuple[dict, dict, dict]:
    if slot_key is not None:
        _weekly_require(
            source.get("section") == "morning_games",
            f"{label} section",
        )
        groups = adopted.get("morning_games") or []
        group = next(
            (
                item
                for item in groups
                if isinstance(item, dict)
                and item.get("group_id") == source.get("group_id")
            ),
            None,
        )
        _weekly_require(group is not None, f"{label} group")
        required_kind = (
            "collective"
            if slot_key in ("collective_1", "collective_2")
            else "free_choice"
        )
        _weekly_require(
            group.get("group_kind") == required_kind,
            f"{label} group_kind",
        )
        game = next(
            (
                item
                for item in group.get("games") or []
                if isinstance(item, dict)
                and item.get("game_id") == source.get("game_id")
            ),
            None,
        )
        _weekly_require(game is not None, f"{label} game")
        daily_item = {
            "source_kind": "daily_plan",
            "manual_item_id": None,
            "daily_plan_id": source.get("daily_plan_id"),
            "content_id": source.get("content_id"),
            "content_version": source.get("content_version"),
            "content_hash": source.get("content_hash"),
            "section": "morning_games",
            "group_id": group.get("group_id"),
            "game_id": game.get("game_id"),
            "name": game.get("name"),
            "shared_objectives": group.get("shared_objectives"),
            "guidance_points": group.get("guidance_points"),
            "focus_guidance": group.get("focus_guidance"),
        }
        return daily_item, group, game
    _weekly_require(
        source.get("section") == "post_group_games",
        f"{label} section",
    )
    groups = adopted.get("post_group_games") or []
    group = next(
        (
            item
            for item in groups
            if isinstance(item, dict)
            and item.get("group_id") == source.get("group_id")
        ),
        None,
    )
    _weekly_require(group is not None, f"{label} group")
    game = next(
        (
            item
            for item in group.get("games") or []
            if isinstance(item, dict)
            and item.get("game_id") == source.get("game_id")
        ),
        None,
    )
    _weekly_require(game is not None, f"{label} game")
    daily_item = {
        "source_kind": "daily_plan",
        "manual_item_id": None,
        "daily_plan_id": source.get("daily_plan_id"),
        "content_id": source.get("content_id"),
        "content_version": source.get("content_version"),
        "content_hash": source.get("content_hash"),
        "section": "post_group_games",
        "group_id": group.get("group_id"),
        "game_id": game.get("game_id"),
        "context_kind": group.get("context_kind"),
        "area": group.get("area"),
        "name": game.get("name"),
        "objectives": group.get("objectives"),
        "guidance": group.get("guidance"),
        "support_strategy": group.get("support_strategy"),
    }
    return daily_item, group, game


def _weekly_resolve_daily_source(
    daily_contents: dict[tuple[str, str], dict],
    source: Mapping[str, Any],
    *,
    plan: dict,
    day_date: str,
    label: str,
    slot_key: str | None,
) -> tuple[dict, dict, dict]:
    adopted = _weekly_source_row(
        daily_contents,
        dict(source),
        plan=plan,
        day_date=day_date,
        label=label,
        check_text=False,
    )
    return _weekly_daily_item_from_adopted(
        adopted, source, slot_key=slot_key, label=label
    )


def _weekly_candidate_daily_row(
    daily_contents: dict[tuple[str, str], dict],
    source: Mapping[str, Any],
    *,
    plan: dict,
    week_dates: set[str],
    label: str,
) -> dict:
    row = daily_contents.get(
        (source.get("daily_plan_id"), source.get("content_id"))
    )
    _weekly_require(row is not None, f"{label} missing daily content")
    _weekly_require(row["version"] == source.get("content_version"), label)
    _weekly_require(row["hash"] == source.get("content_hash"), label)
    _weekly_require(
        row["profile_id"] == plan["profile_id"]
        and row["class_id"] == plan["class_id"]
        and row["term_id"] == plan["term_id"]
        and row["plan_date"] in week_dates,
        f"{label} daily ownership/date",
    )
    return row


def _weekly_verify_candidate_daily_sources(
    candidate_value: Mapping[str, Any],
    *,
    plan: dict,
    daily_contents: dict[tuple[str, str], dict] | None,
) -> None:
    """Reject a stored weekly games candidate whose daily source is forged."""
    if daily_contents is None:
        return
    week_dates = _weekly_week_dates(plan)
    slots = candidate_value.get("outdoor_game_slots")
    if isinstance(slots, Mapping):
        for key in ("collective_1", "collective_2", "free_choice_1"):
            item = slots.get(key)
            if (
                not isinstance(item, Mapping)
                or item.get("source_kind") != "daily_plan"
            ):
                continue
            label = f"weekly candidate {key}"
            row = _weekly_candidate_daily_row(
                daily_contents,
                item,
                plan=plan,
                week_dates=week_dates,
                label=label,
            )
            daily_item, _group, _game = _weekly_daily_item_from_adopted(
                row["adopted"], item, slot_key=key, label=label
            )
            _weekly_require(
                not _weekly_diff_daily_item(
                    dict(item), daily_item, focus=False
                ),
                f"{label} daily source",
            )
    focus = candidate_value.get("focus_area")
    if (
        isinstance(focus, Mapping)
        and focus.get("source_kind") == "daily_plan"
    ):
        label = "weekly candidate focus_area"
        row = _weekly_candidate_daily_row(
            daily_contents,
            focus,
            plan=plan,
            week_dates=week_dates,
            label=label,
        )
        daily_item, _group, _game = _weekly_daily_item_from_adopted(
            row["adopted"], focus, slot_key=None, label=label
        )
        _weekly_require(
            not _weekly_diff_daily_item(dict(focus), daily_item, focus=True),
            f"{label} daily source",
        )


def _weekly_same_daily_identity(previous: Any, current: Any) -> bool:
    if not isinstance(previous, Mapping) or not isinstance(current, Mapping):
        return False
    if (
        previous.get("source_kind") != "daily_plan"
        or current.get("source_kind") != "daily_plan"
    ):
        return False
    return all(
        previous.get(field) == current.get(field)
        for field in (
            "source_kind",
            "daily_plan_id",
            "content_id",
            "content_version",
            "content_hash",
            "section",
            "group_id",
            "game_id",
        )
    )


def _weekly_same_ai_identity(previous: Any, current: Any) -> bool:
    if not isinstance(previous, Mapping) or not isinstance(current, Mapping):
        return False
    if (
        previous.get("source_kind") != "ai_supplement"
        or current.get("source_kind") != "ai_supplement"
    ):
        return False
    return all(
        previous.get(field) == current.get(field)
        for field in _WEEKLY_AI_IDENTITY_FIELDS
    )


def _weekly_override_text_variants(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    editable_fields: tuple[str, ...],
) -> list[dict]:
    changed_fields = tuple(
        field
        for field in editable_fields
        if previous.get(field) != current.get(field)
    )
    if not changed_fields:
        return []
    full = {
        "source_kind": "teacher_override",
        **{field: current.get(field) for field in editable_fields},
    }
    minimal = {
        "source_kind": "teacher_override",
        **{field: current.get(field) for field in changed_fields},
    }
    variants = [full]
    if minimal != full:
        variants.append(minimal)
    unchanged = [
        field for field in editable_fields if field not in set(changed_fields)
    ]
    # Partial API/UI payloads may also repeat unchanged editable fields.  Enumerate
    # only subsets that include every changed field; never guess stripped/lost
    # raw whitespace or a discarded client_key.
    for extra_count in range(1, len(unchanged) + 1):
        for extra in itertools.combinations(unchanged, extra_count):
            included = set(changed_fields) | set(extra)
            body = {
                "source_kind": "teacher_override",
                **{
                    field: current.get(field)
                    for field in editable_fields
                    if field in included
                },
            }
            if body not in variants:
                variants.append(body)
    return variants


def _weekly_selector_patch(current: Mapping[str, Any]) -> dict:
    return {
        "source_kind": "daily_plan",
        "daily_plan_id": current.get("daily_plan_id"),
        "content_id": current.get("content_id"),
        "content_version": current.get("content_version"),
        "content_hash": current.get("content_hash"),
        "section": current.get("section"),
        "group_id": current.get("group_id"),
        "game_id": current.get("game_id"),
    }


def _weekly_slot_patch_variants(previous: Any, current: Any) -> list[Any]:
    if current is None:
        return [None]
    if not isinstance(current, Mapping):
        return []
    kind = current.get("source_kind")
    if kind == "manual":
        if (
            current.get("manual_item_id") is None
            or not isinstance(previous, Mapping)
            or previous.get("source_kind") != "manual"
            or previous.get("manual_item_id")
            != current.get("manual_item_id")
        ):
            # A brand-new manual item's client_key is not persisted anywhere, so
            # its exact request fingerprint cannot be reconstructed.
            return []
        return [
            {
                "source_kind": "manual",
                "manual_item_id": current.get("manual_item_id"),
                "client_key": None,
                "name": current.get("name"),
                "shared_objectives": current.get("shared_objectives"),
                "guidance_points": current.get("guidance_points"),
                "focus_guidance": current.get("focus_guidance"),
            }
        ]
    if kind == "daily_plan":
        if _weekly_same_daily_identity(previous, current):
            return _weekly_override_text_variants(
                previous, current, _WEEKLY_SLOT_TEXT_FIELDS
            )
        return [_weekly_selector_patch(current)]
    if kind == "ai_supplement":
        if _weekly_same_ai_identity(previous, current):
            return _weekly_override_text_variants(
                previous, current, _WEEKLY_SLOT_TEXT_FIELDS
            )
        return []
    return []


def _weekly_focus_patch_variants(previous: Any, current: Any) -> list[Any]:
    if current is None:
        return [None]
    if not isinstance(current, Mapping):
        return []
    kind = current.get("source_kind")
    if kind == "daily_plan":
        if _weekly_same_daily_identity(previous, current):
            return _weekly_override_text_variants(
                previous, current, _WEEKLY_FOCUS_TEXT_FIELDS
            )
        return [_weekly_selector_patch(current)]
    if kind == "ai_supplement":
        if _weekly_same_ai_identity(previous, current):
            return _weekly_override_text_variants(
                previous, current, _WEEKLY_FOCUS_TEXT_FIELDS
            )
        return []
    return []


def _weekly_iter_save_patches(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    limit: int = _WEEKLY_SAVE_PATCH_LIMIT,
):
    """Yield bounded exact save patch shapes, full-UI first, then minimal.

    Only patch-controlled fields are reconstructed.  Read-only daily-follow
    projections in ``deterministic`` source/effective and provenance flags are
    deliberately ignored because the save service derives them.  Candidates are
    generated lazily and capped by ``limit``; no Cartesian list of deep copies is
    materialized.
    """
    if limit <= 0:
        return
    fixed: dict[str, Any] = {}
    if previous.get("theme") != current.get("theme"):
        fixed["theme"] = current.get("theme")
    columns: dict[str, Any] = {}
    previous_columns = previous.get("weekly_columns") or {}
    current_columns = current.get("weekly_columns") or {}
    for key in (
        "key_week_focus",
        "environment_setup",
        "habit_culture",
        "home_cooperation",
    ):
        if previous_columns.get(key) != current_columns.get(key):
            columns[key] = current_columns.get(key)
    if columns:
        fixed["weekly_columns"] = columns
    if previous.get("materials") != current.get("materials"):
        fixed["materials"] = current.get("materials")

    previous_rows = {
        row["date"]: row for row in previous.get("deterministic") or []
    }
    current_rows = {
        row["date"]: row for row in current.get("deterministic") or []
    }
    descriptors: list[tuple[str, str | None]] = []
    option_lists: list[list[Any]] = []
    for date_text, current_row in current_rows.items():
        previous_row = previous_rows.get(date_text)
        if previous_row is None:
            continue
        previous_override = previous_row.get("override") or {}
        current_override = current_row.get("override") or {}
        if previous_override == current_override:
            continue
        full_override = {
            field: current_override.get(field)
            for field in ("morning_talk_topic", "group_activity_theme")
        }
        minimal_override = {
            field: current_override.get(field)
            for field in ("morning_talk_topic", "group_activity_theme")
            if previous_override.get(field) != current_override.get(field)
        }
        options = [full_override]
        if minimal_override != full_override:
            options.append(minimal_override)
        descriptors.append(("deterministic_overrides", date_text))
        option_lists.append(options)

    previous_slots = previous.get("outdoor_game_slots") or {}
    current_slots = current.get("outdoor_game_slots") or {}
    for key in ("collective_1", "collective_2", "free_choice_1"):
        previous_slot = previous_slots.get(key)
        current_slot = current_slots.get(key)
        if previous_slot == current_slot:
            continue
        options = _weekly_slot_patch_variants(previous_slot, current_slot)
        if not options:
            return
        descriptors.append(("outdoor_game_slots", key))
        option_lists.append(options)

    if previous.get("focus_area") != current.get("focus_area"):
        options = _weekly_focus_patch_variants(
            previous.get("focus_area"), current.get("focus_area")
        )
        if not options:
            return
        descriptors.append(("focus_area", None))
        option_lists.append(options)

    def build(choice: tuple[Any, ...]) -> dict:
        patch: dict[str, Any] = copy.deepcopy(fixed)
        deterministic_overrides: dict[str, Any] = {}
        slots: dict[str, Any] = {}
        for (kind, key), value in zip(descriptors, choice):
            if kind == "deterministic_overrides":
                deterministic_overrides[key] = value
            elif kind == "outdoor_game_slots":
                slots[key] = value
            else:
                patch["focus_area"] = value
        if deterministic_overrides:
            patch["deterministic_overrides"] = deterministic_overrides
        if slots:
            patch["outdoor_game_slots"] = slots
        return patch

    if not option_lists:
        yield build(())
        return
    full_indices = tuple(0 for _ in option_lists)
    minimal_indices = tuple(
        1 if len(options) > 1 else 0 for options in option_lists
    )
    yield build(
        tuple(options[0] for options in option_lists)
    )
    yielded = 1
    if yielded >= limit:
        return
    if minimal_indices != full_indices:
        yield build(
            tuple(
                options[index]
                for options, index in zip(option_lists, minimal_indices)
            )
        )
        yielded += 1
        if yielded >= limit:
            return
    ranges = [range(len(options)) for options in option_lists]
    for indices in itertools.product(*ranges):
        if indices == full_indices or indices == minimal_indices:
            continue
        choice = tuple(
            options[index]
            for options, index in zip(option_lists, indices)
        )
        yield build(choice)
        yielded += 1
        if yielded >= limit:
            return


def _weekly_source_history(
    connection: sqlite3.Connection,
    plans: dict[str, dict],
    contents: dict[tuple[str, str], dict],
) -> dict:
    """Collect every weekly draft version and receipt before source checks."""
    from app.local import weekly_plan_operations

    by_plan: dict[str, dict[int, dict]] = {}
    for (plan_id, content_id), item in contents.items():
        by_plan.setdefault(plan_id, {})[item["version"]] = {
            "id": content_id,
            "version": item["version"],
            "hash": item["hash"],
            "content": item["content"],
        }
    operations: list[dict] = []
    for row in connection.execute(
        "SELECT id, profile_id, weekly_plan_id, action, input_fingerprint, "
        "result_draft_id, result_draft_version, result_confirmed_id, "
        "result_confirmed_version, result_snapshot_id, result_token_id, "
        "result_json, request_id FROM local_weekly_plan_operations"
    ).fetchall():
        operation_id = row[0]
        result = _weekly_json(row[11], f"operation {operation_id}")
        try:
            metadata = weekly_plan_operations.validate_metadata(
                result,
                weekly_plan_id=row[2],
                draft_id=row[5],
                draft_version=row[6],
                confirmation_id=row[7],
                confirmation_version=row[8],
                snapshot_id=row[9],
                token_id=row[10],
                action=row[3],
            )
        except LocalWeeklyInvalid as exc:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID",
                f"备份数据库回执 metadata 不合法：{operation_id}",
            ) from exc
        operations.append(
            {
                "id": operation_id,
                "profile_id": row[1],
                "weekly_plan_id": row[2],
                "action": row[3],
                "input_fingerprint": row[4],
                "result_draft_id": row[5],
                "result_draft_version": row[6],
                "request_id": row[12],
                "schema_version": result.get("schema_version"),
                "metadata": metadata,
            }
        )
    v2_keys: dict[tuple[str, str, int, str], set[str]] = {}
    for operation in operations:
        if operation["schema_version"] != 2:
            continue
        operation_id = operation["id"]
        metadata = operation["metadata"]
        _weekly_require(
            operation["action"] == "save",
            f"operation override proof action {operation_id}",
        )
        plan_id = metadata.get("weekly_plan_id")
        _weekly_require(
            isinstance(plan_id, str) and plan_id in plans,
            f"operation override proof plan {operation_id}",
        )
        plan = plans[plan_id]
        _weekly_require(
            operation["profile_id"] == plan["profile_id"],
            f"operation override proof profile {operation_id}",
        )
        draft_id = metadata.get("draft_id")
        draft_version = metadata.get("draft_version")
        _weekly_require(
            isinstance(draft_id, str) and type(draft_version) is int,
            f"operation override proof draft {operation_id}",
        )
        current = by_plan.get(plan_id, {}).get(draft_version)
        _weekly_require(
            current is not None and current["id"] == draft_id,
            f"operation override proof draft {operation_id}",
        )
        _weekly_require(
            draft_version >= 2,
            f"operation override proof previous {operation_id}",
        )
        previous = by_plan.get(plan_id, {}).get(draft_version - 1)
        _weekly_require(
            previous is not None
            and previous["version"] == draft_version - 1,
            f"operation override proof previous {operation_id}",
        )
        try:
            changed = weekly_plan_operations.changed_daily_overrides(
                previous["content"], current["content"]
            )
        except LocalWeeklyInvalid as exc:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID",
                f"备份数据库回执 override 键集不合法：{operation_id}",
            ) from exc
        _weekly_require(
            bool(changed),
            f"operation override changed keys {operation_id}",
        )
        try:
            expected_proof = weekly_plan_operations.override_proof(
                profile_id=operation["profile_id"],
                plan_id=plan_id,
                request_id=operation["request_id"],
                input_fingerprint=operation["input_fingerprint"],
                draft_id=draft_id,
                draft_version=draft_version,
                previous_hash=previous["hash"],
                draft_hash=current["hash"],
                keys=changed,
            )
        except LocalWeeklyInvalid as exc:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID",
                f"备份数据库回执 override proof 不合法：{operation_id}",
            ) from exc
        _weekly_require(
            metadata.get("override_proof") == expected_proof,
            f"operation override proof {operation_id}",
        )
        key = (
            plan_id,
            draft_id,
            draft_version,
            operation["profile_id"],
        )
        v2_keys.setdefault(key, set()).update(changed)

    save_receipts: dict[tuple[str, str, int], list[dict]] = {}
    refresh_receipts: dict[tuple[str, str, int], list[dict]] = {}
    confirm_receipts: dict[tuple[str, str, int], list[dict]] = {}
    for operation in operations:
        draft_id = operation["result_draft_id"]
        draft_version = operation["result_draft_version"]
        if draft_id is None or draft_version is None:
            continue
        plan_id = operation["weekly_plan_id"]
        key = (plan_id, draft_id, draft_version)
        entry: dict[str, Any] = {
            "profile_id": operation["profile_id"],
            "fingerprint": operation["input_fingerprint"],
            "schema_version": operation["schema_version"],
        }
        if operation["schema_version"] == 2:
            entry["v2_keys"] = tuple(
                sorted(
                    v2_keys.get(
                        (
                            plan_id,
                            draft_id,
                            draft_version,
                            operation["profile_id"],
                        ),
                        set(),
                    )
                )
            )
        if operation["action"] == "save":
            save_receipts.setdefault(key, []).append(entry)
        elif operation["action"] == "refresh":
            refresh_receipts.setdefault(key, []).append(entry)
        elif operation["action"] == "confirm":
            confirm_receipts.setdefault(key, []).append(entry)
    adoption_drafts: dict[
        tuple[str, str, int, str], set[tuple[str, str]]
    ] = {}
    table = connection.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type='table' AND name='local_weekly_plan_ai_adoption'"
    ).fetchone()
    if table is not None:
        for (
            profile_id,
            plan_id,
            draft_id,
            draft_version,
            target_key,
            candidate_id,
        ) in connection.execute(
            "SELECT profile_id, weekly_plan_id, draft_id, draft_version, "
            "target_key, candidate_id FROM local_weekly_plan_ai_adoption"
        ).fetchall():
            key = (plan_id, draft_id, draft_version, profile_id)
            adoption_drafts.setdefault(key, set()).add(
                (target_key, candidate_id)
            )
    calendar_revisions: dict[str, tuple[str, int]] = {}
    if connection.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type='table' AND name='local_calendar_revisions'"
    ).fetchone() is not None:
        for revision_id, term_id, revision_no in connection.execute(
            "SELECT id, term_id, revision_no FROM local_calendar_revisions"
        ).fetchall():
            calendar_revisions[str(revision_id)] = (
                str(term_id), revision_no
            )
    return {
        "plans": by_plan,
        "operations": operations,
        "save_receipts": save_receipts,
        "refresh_receipts": refresh_receipts,
        "confirm_receipts": confirm_receipts,
        "adoption_drafts": adoption_drafts,
        "calendar_revisions": calendar_revisions,
        "source_state": {},
        "transition_cache": {},
    }


def _weekly_save_transition_patch(
    history: dict,
    plan: dict,
    record: dict,
    previous: dict | None,
) -> dict | None:
    cache = history["transition_cache"]
    key = (plan["id"], record["id"], record["version"])
    if key in cache:
        return cache[key]
    result: dict | None = None
    if (
        previous is not None
        and previous["version"] == record["version"] - 1
    ):
        receipts = [
            item
            for item in history["save_receipts"].get(
                (plan["id"], record["id"], record["version"]), []
            )
            if item.get("profile_id") == plan["profile_id"]
            and item.get("schema_version", 1) == 1
        ]
        fingerprints = {
            item.get("fingerprint")
            for item in receipts
            if isinstance(item.get("fingerprint"), str)
        }
        if fingerprints:
            from app.local import weekly_plan_operations

            for patch in _weekly_iter_save_patches(
                previous["content"], record["content"]
            ):
                expected = weekly_plan_operations.fingerprint(
                    "save",
                    {
                        "plan_id": plan["id"],
                        "expected_draft_version": previous["version"],
                        "patch": patch,
                    },
                )
                if expected in fingerprints:
                    result = patch
                    break
    cache[key] = result
    return result


def _weekly_save_receipt_exists(
    history: dict,
    plan: dict,
    record: dict,
    previous: dict | None,
) -> bool:
    if (
        previous is None
        or previous["version"] != record["version"] - 1
    ):
        return False
    return any(
        item.get("profile_id") == plan["profile_id"]
        for item in history.get("save_receipts", {}).get(
            (plan["id"], record["id"], record["version"]), []
        )
    )


def _weekly_v2_override_covers(
    history: dict,
    plan: dict,
    record: dict,
    item_key: str,
) -> bool:
    slot_name = (
        "focus_area"
        if item_key == "focus_area"
        else item_key.split(":", 1)[1]
    )
    return any(
        item.get("profile_id") == plan["profile_id"]
        and item.get("schema_version") == 2
        and slot_name in (item.get("v2_keys") or ())
        for item in history.get("save_receipts", {}).get(
            (plan["id"], record["id"], record["version"]), []
        )
    )


def _weekly_transition_is_refresh(
    history: dict,
    plan: dict,
    record: dict,
    previous: dict | None,
) -> bool:
    if (
        previous is None
        or previous["version"] != record["version"] - 1
    ):
        return False
    return any(
        item.get("profile_id") == plan["profile_id"]
        for item in history.get("refresh_receipts", {}).get(
            (plan["id"], record["id"], record["version"]), []
        )
    )


def _weekly_without_edit_flags(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: _weekly_without_edit_flags(item)
            for key, item in value.items()
            if key not in ("manual_edited", "edited")
        }
    if isinstance(value, list):
        return [_weekly_without_edit_flags(item) for item in value]
    return value


def _weekly_confirm_follow_matches(
    previous_content: dict, current_content: dict
) -> bool:
    if previous_content.get("schema_version") != current_content.get(
        "schema_version"
    ):
        return False
    for key in (
        "theme",
        "outdoor_game_slots",
        "focus_area",
        "weekly_columns",
        "materials",
        "ai_provenance",
        "materials_provenance",
        "calendar_basis",
    ):
        if previous_content.get(key) != current_content.get(key):
            return False
    previous_rows = {
        row["date"]: row
        for row in previous_content.get("deterministic") or []
    }
    current_rows = {
        row["date"]: row
        for row in current_content.get("deterministic") or []
    }
    if set(previous_rows) != set(current_rows):
        return False
    for date_text, previous_row in previous_rows.items():
        current_row = current_rows[date_text]
        if (
            previous_row.get("day_state") != current_row.get("day_state")
            or previous_row.get("override") != current_row.get("override")
        ):
            return False
    previous_manifest = previous_content.get("source_manifest") or {}
    current_manifest = current_content.get("source_manifest") or {}
    return {
        key: value
        for key, value in previous_manifest.items()
        if key != "sources"
    } == {
        key: value
        for key, value in current_manifest.items()
        if key != "sources"
    }


def _weekly_transition_is_confirm(
    history: dict,
    plan: dict,
    record: dict,
    previous: dict | None,
) -> bool:
    if (
        previous is None
        or previous["version"] != record["version"] - 1
    ):
        return False
    receipts = [
        item
        for item in history.get("confirm_receipts", {}).get(
            (plan["id"], record["id"], record["version"]), []
        )
        if item.get("profile_id") == plan["profile_id"]
    ]
    return bool(receipts) and _weekly_confirm_follow_matches(
        previous["content"], record["content"]
    )


def _weekly_transition_is_adoption(
    history: dict,
    plan: dict,
    record: dict,
    previous: dict | None,
) -> bool:
    if (
        previous is None
        or previous["version"] != record["version"] - 1
    ):
        return False
    return (
        plan["id"],
        record["id"],
        record["version"],
        plan["profile_id"],
    ) in history.get("adoption_drafts", {})


def _weekly_transition_is_calendar_repair(
    history: dict,
    plan: dict,
    previous: dict | None,
    record: dict,
) -> bool:
    if (
        previous is None
        or previous["version"] != record["version"] - 1
    ):
        return False
    previous_content = previous["content"]
    current_content = record["content"]
    previous_calendar = previous_content.get("calendar_basis") or {}
    current_calendar = current_content.get("calendar_basis") or {}
    previous_revision = previous_calendar.get("calendar_revision_id")
    current_revision = current_calendar.get("calendar_revision_id")
    if (
        not isinstance(previous_revision, str)
        or not isinstance(current_revision, str)
        or previous_revision == current_revision
    ):
        return False
    revisions = history.get("calendar_revisions") or {}
    previous_info = revisions.get(previous_revision)
    current_info = revisions.get(current_revision)
    if (
        previous_info is None
        or current_info is None
        or previous_info[0] != plan["term_id"]
        or current_info[0] != plan["term_id"]
        or current_info[1] <= previous_info[1]
    ):
        return False
    if any(
        previous_content.get(key) != current_content.get(key)
        for key in ("theme", "weekly_columns", "materials")
    ):
        return False
    previous_rows = {
        row["date"]: row
        for row in previous_content.get("deterministic") or []
    }
    current_rows = {
        row["date"]: row
        for row in current_content.get("deterministic") or []
    }
    if set(previous_rows) != set(current_rows):
        return False
    for date_text, previous_row in previous_rows.items():
        if previous_row.get("override") != current_rows[date_text].get(
            "override"
        ):
            return False
    previous_manifest = previous_content.get("source_manifest") or {}
    current_manifest = current_content.get("source_manifest") or {}
    for key in (
        "profile_id",
        "class_id",
        "term_id",
        "week_anchor_date",
        "week_number",
        "header",
    ):
        if previous_manifest.get(key) != current_manifest.get(key):
            return False
    if _weekly_without_edit_flags(
        previous_content.get("ai_provenance")
    ) != _weekly_without_edit_flags(current_content.get("ai_provenance")):
        return False
    if _weekly_without_edit_flags(
        previous_content.get("materials_provenance")
    ) != _weekly_without_edit_flags(
        current_content.get("materials_provenance")
    ):
        return False
    return True


def _weekly_transition_recognized_for_inheritance(
    history: dict,
    plan: dict,
    record: dict,
    previous: dict | None,
) -> bool:
    if (
        previous is None
        or previous["version"] != record["version"] - 1
    ):
        return False
    if _weekly_save_receipt_exists(history, plan, record, previous):
        return True
    if _weekly_transition_is_refresh(history, plan, record, previous):
        return True
    if _weekly_transition_is_confirm(history, plan, record, previous):
        return True
    if _weekly_transition_is_adoption(history, plan, record, previous):
        return True
    return _weekly_transition_is_calendar_repair(
        history, plan, previous, record
    )


def _weekly_patch_teacher_override_applies(
    patch: dict,
    previous_content: dict,
    current_item: dict,
    *,
    item_key: str,
    focus: bool,
) -> bool:
    if focus:
        body = patch.get("focus_area")
        previous_item = previous_content.get("focus_area")
        path = "focus_area"
        slot_key = None
    else:
        slot_key = item_key.split(":", 1)[1]
        slots = patch.get("outdoor_game_slots")
        body = slots.get(slot_key) if isinstance(slots, dict) else None
        previous_item = (
            (previous_content.get("outdoor_game_slots") or {}).get(slot_key)
        )
        path = f"outdoor_game_slots.{slot_key}"
    if not isinstance(body, dict) or body.get("source_kind") != "teacher_override":
        return False
    if (
        not isinstance(previous_item, dict)
        or previous_item.get("source_kind") != "daily_plan"
    ):
        return False
    from app.local import weekly_plan_content

    try:
        result = weekly_plan_content._teacher_override(
            previous_item,
            body,
            path,
            slot_key=slot_key,
            focus=focus,
        )
    except Exception:  # noqa: BLE001 - invalid override evidence refuses
        return False
    return result == current_item


def _weekly_refresh_preserves_item(
    previous_item: dict,
    current_item: dict,
    daily_item: dict,
    *,
    focus: bool,
) -> bool:
    identity_fields = (
        _WEEKLY_FOCUS_IDENTITY_FIELDS
        if focus
        else _WEEKLY_SLOT_IDENTITY_FIELDS
    )
    if any(
        previous_item.get(field) != current_item.get(field)
        for field in identity_fields
    ):
        return False
    if current_item.get("source_kind") != "daily_plan":
        return False
    expected = copy.deepcopy(daily_item)
    fields = (
        _WEEKLY_FOCUS_TEXT_FIELDS if focus else _WEEKLY_SLOT_TEXT_FIELDS
    )
    for field in fields:
        raw_value = previous_item.get(field)
        if raw_value is None:
            expected[field] = daily_item.get(field)
        elif isinstance(raw_value, str):
            if raw_value == "":
                expected[field] = ""
            elif raw_value.strip() and raw_value != daily_item.get(field):
                expected[field] = raw_value
        else:
            expected[field] = daily_item.get(field)
    return current_item == expected


def _weekly_item_scope(item_key: str) -> str:
    return (
        "focus_area"
        if item_key == "focus_area"
        else item_key.split(":", 1)[1]
    )


def _weekly_adoption_provenance_entry(
    content: dict, scope: str
) -> dict | None:
    provenance = content.get("ai_provenance")
    if not isinstance(provenance, dict):
        return None
    if scope == "games":
        entry = provenance.get("games")
    else:
        scoped = provenance.get("game_scopes")
        entry = scoped.get(scope) if isinstance(scoped, dict) else None
    return entry if isinstance(entry, dict) else None


def _weekly_adoption_binding(scope: str, entry: dict) -> dict:
    immutable = {
        key: copy.deepcopy(entry.get(key))
        for key in _ADOPTION_IMMUTABLE
    }
    return {
        "scope": scope,
        "adopted_draft_id": entry.get("adopted_draft_id"),
        "adopted_draft_version": entry.get("adopted_draft_version"),
        "candidate_id": entry.get("candidate_id"),
        "immutable_hash": _weekly_hash(immutable),
    }


def _weekly_origin_adoption_binding(
    history: dict | None,
    plan: dict,
    content: dict,
    content_id: str | None,
    content_version: int | None,
    item_key: str,
) -> dict | None:
    if (
        history is None
        or content_id is None
        or content_version is None
    ):
        return None
    events = history.get("adoption_drafts", {}).get(
        (plan["id"], content_id, content_version, plan["profile_id"])
    )
    if not events:
        return None
    provenance = content.get("ai_provenance")
    if not isinstance(provenance, dict):
        return None
    scope_key = _weekly_item_scope(item_key)
    matches: list[tuple[str, dict]] = []
    games = provenance.get("games")
    if (
        isinstance(games, dict)
        and games.get("adopted_draft_id") == content_id
        and games.get("adopted_draft_version") == content_version
    ):
        matches.append(("games", games))
    scoped = provenance.get("game_scopes")
    if isinstance(scoped, dict):
        entry = scoped.get(scope_key)
        if (
            isinstance(entry, dict)
            and entry.get("adopted_draft_id") == content_id
            and entry.get("adopted_draft_version") == content_version
        ):
            matches.append((scope_key, entry))
    if len(matches) != 1:
        return None
    scope, entry = matches[0]
    candidate_id = entry.get("candidate_id")
    if not isinstance(candidate_id, str) or (
        "games", candidate_id
    ) not in events:
        return None
    return _weekly_adoption_binding(scope, entry)


def _weekly_adoption_binding_current(
    content: dict, item_key: str, binding: Any
) -> bool:
    if not isinstance(binding, dict):
        return False
    scope = binding.get("scope")
    if scope not in ("games", _weekly_item_scope(item_key)):
        return False
    entry = _weekly_adoption_provenance_entry(content, str(scope))
    if not isinstance(entry, dict):
        return False
    if (
        entry.get("adopted_draft_id") != binding.get("adopted_draft_id")
        or entry.get("adopted_draft_version")
        != binding.get("adopted_draft_version")
        or entry.get("candidate_id") != binding.get("candidate_id")
    ):
        return False
    immutable = {
        key: copy.deepcopy(entry.get(key))
        for key in _ADOPTION_IMMUTABLE
    }
    return _weekly_hash(immutable) == binding.get("immutable_hash")


def _weekly_adoption_entries(content: dict) -> list[tuple[str, dict]]:
    provenance = content.get("ai_provenance")
    if not isinstance(provenance, dict):
        return []
    entries: list[tuple[str, dict]] = []
    games = provenance.get("games")
    if isinstance(games, dict):
        entries.append(("games", games))
    scoped = provenance.get("game_scopes")
    if isinstance(scoped, dict):
        for scope, entry in scoped.items():
            if isinstance(entry, dict):
                entries.append((str(scope), entry))
    return entries


def _weekly_save_preserves_provenance(
    previous_content: dict, current_content: dict
) -> bool:
    previous_entries = dict(_weekly_adoption_entries(previous_content))
    current_entries = dict(_weekly_adoption_entries(current_content))
    if set(previous_entries) != set(current_entries):
        return False
    for scope, entry in previous_entries.items():
        current_entry = current_entries[scope]
        if _weekly_adoption_binding(
            scope, entry
        ) != _weekly_adoption_binding(scope, current_entry):
            return False
    return True


def _weekly_inherited_source_evidence(
    previous_kind: Any,
    previous_ref: Any,
    content: dict,
    item_key: str,
) -> dict | None:
    if previous_kind == "save":
        return {"kind": "save"}
    if previous_kind == "adoption" and _weekly_adoption_binding_current(
        content, item_key, previous_ref
    ):
        return {"kind": "adoption", "adoption_ref": previous_ref}
    return None


def _weekly_item_source_evidence(
    *,
    content: dict,
    content_id: str | None,
    content_version: int | None,
    record: dict | None,
    previous: dict | None,
    history: dict,
    plan: dict,
    item_key: str,
    item: dict,
    daily_item: dict,
    focus: bool,
    origin_binding: dict | None,
) -> dict | None:
    """Return evidence anchoring one daily-source difference.

    Only a new difference on this version reconstructs the same-slot old save
    patch.  An unchanged item inherits adjacent verified evidence without
    requiring unrelated save fields (for example a new manual client_key) to be
    reversible.
    """
    if content_id is None or content_version is None or record is None:
        return None
    if origin_binding is not None:
        return {"kind": "adoption", "adoption_ref": origin_binding}
    if (
        previous is None
        or previous["version"] != content_version - 1
    ):
        return None
    previous_state = history["source_state"].get(
        (plan["id"], previous["version"]), {}
    )
    previous_entry = previous_state.get(item_key)
    if isinstance(previous_entry, dict):
        previous_item = previous_entry.get("item")
        previous_kind = previous_entry.get("kind")
        previous_ref = previous_entry.get("adoption_ref")
        if previous_item == item:
            if not _weekly_transition_recognized_for_inheritance(
                history, plan, record, previous
            ):
                return None
            return _weekly_inherited_source_evidence(
                previous_kind, previous_ref, content, item_key
            )
        if (
            isinstance(previous_item, dict)
            and (
                _weekly_transition_is_refresh(
                    history, plan, record, previous
                )
                or _weekly_transition_is_calendar_repair(
                    history, plan, previous, record
                )
            )
            and _weekly_refresh_preserves_item(
                previous_item, item, daily_item, focus=focus
            )
        ):
            return _weekly_inherited_source_evidence(
                previous_kind, previous_ref, content, item_key
            )
    if (
        _weekly_v2_override_covers(history, plan, record, item_key)
        and _weekly_save_preserves_provenance(previous["content"], content)
    ):
        return {"kind": "save"}
    patch = _weekly_save_transition_patch(
        history, plan, record, previous
    )
    if (
        patch is not None
        and _weekly_patch_teacher_override_applies(
            patch,
            previous["content"],
            item,
            item_key=item_key,
            focus=focus,
        )
        and _weekly_save_preserves_provenance(
            previous["content"], content
        )
    ):
        return {"kind": "save"}
    return None


def _weekly_validate_sources(
    content: dict,
    plan: dict,
    daily_contents: dict[tuple[str, str], dict],
    *,
    content_id: str | None = None,
    content_version: int | None = None,
    history: dict | None = None,
) -> None:
    week_dates = _weekly_week_dates(plan)
    manifest = content["source_manifest"]
    for item in manifest.get("sources") or []:
        if not isinstance(item, dict) or item.get("daily_plan_id") is None:
            continue
        _weekly_source_row(
            daily_contents,
            item,
            plan=plan,
            day_date=item["date"],
            label="manifest source",
            check_text=False,
        )
    for row in content["deterministic"]:
        source = row.get("source")
        if source is not None:
            _weekly_source_row(
                daily_contents,
                source,
                plan=plan,
                day_date=row["date"],
                label="deterministic source",
                check_text=True,
            )
    record: dict | None = None
    if (
        history is not None
        and content_id is not None
        and content_version is not None
    ):
        record = history["plans"].get(plan["id"], {}).get(content_version)
        _weekly_require(
            record is not None and record["id"] == content_id,
            "weekly source history",
        )
    previous = (
        history["plans"].get(plan["id"], {}).get(content_version - 1)
        if history is not None and content_version is not None
        else None
    )
    state: dict[str, dict] = {}
    origin_bindings: dict[str, dict | None] = {}

    def origin_binding_for(item_key: str) -> dict | None:
        if item_key not in origin_bindings:
            origin_bindings[item_key] = _weekly_origin_adoption_binding(
                history,
                plan,
                content,
                content_id,
                content_version,
                item_key,
            )
        return origin_bindings[item_key]

    for key, slot in content["outdoor_game_slots"].items():
        if slot is None or slot.get("source_kind") != "daily_plan":
            continue
        label = f"outdoor slot {key}"
        item_key = f"slot:{key}"
        source_date = _weekly_slot_source_date(
            slot, daily_contents, week_dates
        )
        _weekly_require(
            source_date is not None, f"{label} source date"
        )
        daily_item, group, _game = _weekly_resolve_daily_source(
            daily_contents,
            slot,
            plan=plan,
            day_date=source_date,
            label=label,
            slot_key=key,
        )
        changed = _weekly_diff_daily_item(slot, daily_item, focus=False)
        mismatch = bool(changed)
        changed = set(changed)
        origin_binding = origin_binding_for(item_key)
        objective_origin = False
        if (
            key == "free_choice_1"
            and "shared_objectives" in changed
            and (
                history is None
                or (
                    origin_binding is not None
                    and origin_binding.get("scope") == "free_choice_1"
                )
            )
            and _weekly_free_choice_objective_evidence(content, slot, group)
        ):
            changed.discard("shared_objectives")
            objective_origin = True
        evidence: dict | None = None
        if changed:
            evidence = (
                _weekly_item_source_evidence(
                    content=content,
                    content_id=content_id,
                    content_version=content_version,
                    record=record,
                    previous=previous,
                    history=history,
                    plan=plan,
                    item_key=item_key,
                    item=slot,
                    daily_item=daily_item,
                    focus=False,
                    origin_binding=origin_binding,
                )
                if history is not None
                else None
            )
            _weekly_require(
                evidence is not None, f"{label} text"
            )
        if history is not None and (mismatch or evidence is not None):
            if evidence is None and objective_origin:
                evidence = {
                    "kind": "adoption",
                    "adoption_ref": origin_binding,
                }
            state[item_key] = {
                "item": copy.deepcopy(slot),
                "kind": evidence["kind"] if evidence else "adoption",
                "adoption_ref": (
                    evidence.get("adoption_ref") if evidence else None
                ),
            }
    focus = content.get("focus_area")
    if focus is not None and focus.get("source_kind") == "daily_plan":
        source_date = _weekly_slot_source_date(
            focus, daily_contents, week_dates
        )
        _weekly_require(
            source_date is not None, "focus area source date"
        )
        daily_item, _group, _game = _weekly_resolve_daily_source(
            daily_contents,
            focus,
            plan=plan,
            day_date=source_date,
            label="focus area",
            slot_key=None,
        )
        changed = _weekly_diff_daily_item(focus, daily_item, focus=True)
        mismatch = bool(changed)
        changed = set(changed)
        item_key = "focus_area"
        origin_binding = origin_binding_for(item_key)
        evidence = None
        if changed:
            evidence = (
                _weekly_item_source_evidence(
                    content=content,
                    content_id=content_id,
                    content_version=content_version,
                    record=record,
                    previous=previous,
                    history=history,
                    plan=plan,
                    item_key=item_key,
                    item=focus,
                    daily_item=daily_item,
                    focus=True,
                    origin_binding=origin_binding,
                )
                if history is not None
                else None
            )
            _weekly_require(
                evidence is not None, "focus area text"
            )
        if history is not None and (mismatch or evidence is not None):
            state[item_key] = {
                "item": copy.deepcopy(focus),
                "kind": evidence["kind"] if evidence else "adoption",
                "adoption_ref": (
                    evidence.get("adoption_ref") if evidence else None
                ),
            }
    if (
        history is not None
        and content_version is not None
    ):
        history["source_state"][(plan["id"], content_version)] = state


def _weekly_validate_export_manifest(
    manifest: Any,
    *,
    contents: dict[tuple[str, str], dict],
    confirmation_rows: dict[tuple[str, str], dict],
) -> dict:
    from app.local import weekly_plan_snapshot

    try:
        manifest = weekly_plan_snapshot.validate_export_manifest(manifest)
    except LocalWeeklyInvalid as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库导出 manifest 不合法"
        ) from exc
    for item in manifest["items"]:
        plan_id = item["weekly_plan_id"]
        draft_id = item["draft_id"]
        confirmation_id = item["confirmation_id"]
        row = confirmation_rows.get((plan_id, confirmation_id))
        snapshot = row.get("snapshot") if row else None
        if (
            row is None
            or row.get("version") != item["confirmation_version"]
            or row.get("hash") != item["confirmation_hash"]
            or snapshot is None
            or snapshot.get("draft_id") != draft_id
            or snapshot.get("draft_version") != item["draft_version"]
            or snapshot.get("content_hash") != item["content_hash"]
            or snapshot.get("weekly_plan_id") != plan_id
        ):
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "备份数据库导出确认引用不合法"
            )
        projection = {
            key: item[key]
            for key in weekly_plan_snapshot.SNAPSHOT_KEYS
        }
        for key in weekly_plan_snapshot.SNAPSHOT_OPTIONAL_KEYS:
            if key in item:
                projection[key] = item[key]
        if projection != snapshot:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "备份数据库导出 item 快照投影不匹配"
            )
        content = contents.get((plan_id, draft_id))
        if content is None or content["hash"] != item["content_hash"]:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "备份数据库导出草稿引用不合法"
            )
    return manifest


def _weekly_reconstruct_adoption(connection: sqlite3.Connection, plans: dict[str, dict],
                                 contents: dict[tuple[str, str], dict],
                                 candidates: dict[str, tuple], provenance: dict,
                                 origin_id: str, origin_version: int,
                                 target: str,
                                 *, game_scope: str | None = None,
                                 daily_contents: dict[tuple[str, str], dict] | None = None) -> None:
    from app.local import weekly_ai_contracts, weekly_ai_inputs
    from app.local import weekly_plan_content
    candidate = candidates.get(provenance.get("candidate_id"))
    _weekly_require(candidate is not None, "weekly origin candidate row")
    _weekly_require(candidate[7] == provenance.get("input_id"),
                    "weekly origin candidate input")
    _weekly_require(candidate[6] == provenance.get("execution_id"),
                    "weekly origin candidate execution")
    candidate_scope = _weekly_input_game_scope(
        connection, candidate[7], label="weekly origin candidate"
    )
    _weekly_require(candidate_scope == game_scope,
                    "weekly origin candidate scope")
    task = connection.execute(
        "SELECT id, profile_id, source_kind, source_id, weekly_plan_id, "
        "input_id, task_type FROM local_ai_tasks WHERE id=?", (candidate[5],)
    ).fetchone()
    execution = connection.execute(
        "SELECT task_id, profile_id, source_kind, source_id, weekly_plan_id, "
        "input_id, contract_version FROM local_ai_executions WHERE id=?",
        (candidate[6],),
    ).fetchone()
    _weekly_require(
        task is not None and task[1] == provenance.get("adopter_profile_id")
        and task[2] == "weekly_plan" and task[4] == plans[candidate[4]]["id"]
        and task[5] == candidate[7] and task[6] == candidate[8],
        "weekly origin task binding",
    )
    _weekly_require(
        execution is not None and execution[0] == candidate[5]
        and execution[1] == provenance.get("adopter_profile_id")
        and execution[2] == "weekly_plan" and execution[4] == plans[candidate[4]]["id"]
        and execution[5] == candidate[7]
        and execution[6] == candidate[12] == provenance.get("contract_version"),
        "weekly origin execution binding",
    )
    input_row = connection.execute(
        "SELECT profile_id, source_kind, source_id, weekly_plan_id, "
        "weekly_draft_id, source_revision, dependency_hash, task_type, "
        "dependencies_json FROM local_ai_inputs WHERE id=?", (candidate[7],)
    ).fetchone()
    _weekly_require(
        input_row is not None and input_row[0] == provenance.get("adopter_profile_id")
        and input_row[1] == "weekly_plan" and input_row[2] == plans[candidate[4]]["id"]
        and input_row[3] == plans[candidate[4]]["id"]
        and input_row[7] == candidate[8]
        and input_row[6] == provenance.get("dependency_hash"),
        "weekly origin actual input binding",
    )
    _weekly_require(
        weekly_ai_contracts.target_for_task(candidate[8]) == target,
        "weekly origin candidate target",
    )
    deps = _weekly_json(input_row[8], "weekly origin dependencies")
    business = weekly_ai_inputs.build_business_dependency_view(deps)
    basis = {key: business[key] for key in (
        "schema_version", "target", "grade", "theme", "manual_text",
        "daily_sources", "selected", "config", "calendar")}
    _weekly_require(basis["target"] == target, "weekly origin basis target")
    _weekly_require(_weekly_canonical(basis) == _weekly_canonical(provenance["basis"]),
                    "weekly origin actual basis")
    manifest = weekly_ai_inputs.server_manifest_from_dependencies(deps)
    try:
        raw = _weekly_json(candidate[10], "weekly origin candidate value")
        candidate_value = weekly_ai_contracts.validate_stored_candidate(
            candidate[8], raw, server_manifest=manifest
        )
    except Exception as exc:  # noqa: BLE001 - pure candidate refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库周计划采用候选原点无法规范化"
        ) from exc
    if target == "games":
        _weekly_verify_candidate_daily_sources(
            candidate_value,
            plan=plans[candidate[4]],
            daily_contents=daily_contents,
        )
    meta = {key: provenance[key] for key in (
        "candidate_id", "candidate_hash", "input_id", "execution_id",
        "contract_version", "dependency_hash", "adopter_profile_id",
        "adopted_draft_id", "adopted_draft_version", "adopted_at")}
    before = next(
        (item for (plan_key, _content_key), item in contents.items()
         if plan_key == plans[candidate[4]]["id"]
         and item["version"] == origin_version - 1), None)
    _weekly_require(before is not None, "weekly origin before draft")
    origin_content = contents[(plans[candidate[4]]["id"], origin_id)]["content"]
    ai_ids = None
    if target == "games":
        ai_ids = {}
        value = provenance["adopted_value"]
        candidate_slots = candidate_value.get("outdoor_game_slots")
        for slot_key in ("collective_1", "collective_2", "free_choice_1"):
            item = (value.get("outdoor_game_slots") or {}).get(slot_key)
            if isinstance(item, dict) and item.get("source_kind") == "ai_supplement":
                ai_ids[slot_key] = item["ai_item_id"]
            else:
                # A scoped free-choice objective repair merges a generated AI
                # candidate into a daily/manual item, so the candidate's
                # stable ai_item_id is intentionally not stored in content.
                # finalize_games_value still needs a placeholder to rebuild the
                # candidate before the merge discards it again.
                candidate_item = (
                    candidate_slots.get(slot_key)
                    if isinstance(candidate_slots, dict)
                    else None
                )
                if (
                    isinstance(candidate_item, dict)
                    and candidate_item.get("source_kind") == "ai_supplement"
                ):
                    ai_ids[slot_key] = f"recon-{slot_key}"
        focus = value.get("focus_area")
        if isinstance(focus, dict) and focus.get("source_kind") == "ai_supplement":
            ai_ids["focus_area"] = focus["ai_item_id"]
    edited_value = None
    if target == "games":
        if game_scope is not None:
            edited_value = _weekly_scoped_edited_value(
                candidate_value, provenance, origin_content, game_scope
            )
        else:
            edited_value = _weekly_full_games_edited_value(
                candidate_value, provenance, origin_content
            )
    elif target in weekly_plan_content.WEEKLY_COLUMN_KEYS:
        edited_value = _weekly_column_edited_value(
            target, candidate_value, provenance, origin_content
        )
    elif target == "materials":
        edited_value = _weekly_materials_edited_value(
            candidate_value, provenance, origin_content
        )

    def _apply_expected(edit_value):
        return weekly_plan_content.apply_weekly_ai_adoption(
            before["content"], target=target, candidate_value=candidate_value,
            adoption=meta, basis=basis,
            edited_value=edit_value,
            server_manifest=manifest if target == "materials" else None,
            ai_item_ids=ai_ids if target == "games" else None,
            game_scope=game_scope,
        )

    try:
        expected = _apply_expected(edited_value)
    except Exception as exc:  # noqa: BLE001 - pure reconstruction refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库周计划采用目标无法重建"
        ) from exc
    if target == "games" and game_scope == "free_choice_1":
        expected_slot = expected["outdoor_game_slots"].get("free_choice_1")
        origin_slot = origin_content["outdoor_game_slots"].get("free_choice_1")
        origin_provenance = (
            (origin_content.get("ai_provenance") or {})
            .get(weekly_plan_content.SCOPED_GAMES_PROVENANCE_KEY)
            or {}
        ).get("free_choice_1")
        scoped_matches = (
            isinstance(origin_slot, dict)
            and isinstance(expected_slot, dict)
            and expected_slot == origin_slot
            and expected["focus_area"] == origin_content["focus_area"]
            and all(
                expected["outdoor_game_slots"].get(key)
                == origin_content["outdoor_game_slots"].get(key)
                for key in ("collective_1", "collective_2")
            )
            and ((expected.get("ai_provenance") or {}).get(
                weekly_plan_content.SCOPED_GAMES_PROVENANCE_KEY
            ) or {}).get("free_choice_1")
            == origin_provenance
        )
        if not scoped_matches and edited_value is None:
            from app.local import weekly_ai_adoption
            # A teacher edit at adoption time is stored in the adoption draft
            # (the original candidate row itself is never rewritten).  The
            # merge path stores the effective merged result as adopted_value,
            # so reconstruct the edit strictly through the documented editable
            # field contract instead of treating adopted_value as the origin.
            adopted = provenance.get("adopted_value")
            adopted_slot = (
                ((adopted.get("outdoor_game_slots") or {}).get("free_choice_1"))
                if isinstance(adopted, dict)
                else None
            )
            if (
                isinstance(origin_slot, dict)
                and isinstance(expected_slot, dict)
                and adopted_slot == origin_slot
            ):
                differing = {
                    key
                    for key in set(expected_slot) | set(origin_slot)
                    if expected_slot.get(key) != origin_slot.get(key)
                }
                editable = set(weekly_ai_adoption._GAME_SLOT_EDIT_FIELDS)
                if differing and differing.issubset(editable):
                    try:
                        edit_fields = {
                            key: origin_slot.get(key) for key in differing
                        }
                        edited_candidate = weekly_ai_adoption._apply_candidate_edit(
                            "games",
                            candidate_value,
                            {"outdoor_game_slots": {"free_choice_1": edit_fields}},
                        )
                    except Exception as exc:  # noqa: BLE001 - edit contract refusal
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库周计划采用编辑无法重建",
                        ) from exc
                    try:
                        expected = _apply_expected(edited_candidate)
                    except Exception as exc:  # noqa: BLE001 - pure refusal
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库周计划采用目标无法重建",
                        ) from exc
    if target == "games":
        if game_scope is None:
            _weekly_require(
                expected["outdoor_game_slots"] == origin_content["outdoor_game_slots"]
                and expected["focus_area"] == origin_content["focus_area"]
                and expected["ai_provenance"]["games"]
                == origin_content["ai_provenance"]["games"]
                and expected["ai_provenance"]["games"].get("manual_edited")
                is (edited_value is not None),
                "weekly origin games value",
            )
        else:
            scoped_key = weekly_plan_content.SCOPED_GAMES_PROVENANCE_KEY
            expected_scoped = (expected.get("ai_provenance") or {}).get(scoped_key) or {}
            origin_scoped = (origin_content.get("ai_provenance") or {}).get(scoped_key) or {}
            expected_siblings = {
                key: value
                for key, value in expected["outdoor_game_slots"].items()
                if key != game_scope
            }
            origin_siblings = {
                key: value
                for key, value in origin_content["outdoor_game_slots"].items()
                if key != game_scope
            }
            _weekly_require(
                expected_siblings == origin_siblings
                and expected["focus_area"] == origin_content["focus_area"],
                "weekly origin scoped games siblings",
            )
            if game_scope == "focus_area":
                _weekly_require(
                    expected["focus_area"] == origin_content["focus_area"],
                    "weekly origin scoped focus value",
                )
            else:
                _weekly_require(
                    expected["outdoor_game_slots"].get(game_scope)
                    == origin_content["outdoor_game_slots"].get(game_scope),
                    "weekly origin scoped games value",
                )
            _weekly_require(
                expected_scoped == origin_scoped,
                "weekly origin scoped games provenance",
            )
    elif target == "materials":
        _weekly_require(
            expected["materials"] == origin_content["materials"]
            and expected["materials_provenance"]
            == origin_content["materials_provenance"]
            and expected["materials_provenance"].get("edited")
            is (edited_value is not None),
            "weekly origin materials value",
        )
    else:
        _weekly_require(
            expected["weekly_columns"][target]
            == origin_content["weekly_columns"][target]
            and expected["ai_provenance"][target]
            == origin_content["ai_provenance"][target]
            and expected["ai_provenance"][target].get("manual_edited")
            is (edited_value is not None),
            "weekly origin column value",
        )
    expected_hash = _weekly_target_digest(expected, target, game_scope)
    _weekly_require(
        _weekly_target_digest(origin_content, target, game_scope) == expected_hash,
        "weekly origin target hash",
    )

def _weekly_ai_origin_chain(connection: sqlite3.Connection, plan: dict,
                            candidates: dict[str, tuple], provenance: dict,
                            origin_id: str, origin_version: int) -> None:
    profile_id = plan["profile_id"]
    candidate = candidates.get(provenance.get("candidate_id"))
    _weekly_require(candidate is not None and candidate[1] == profile_id
                    and candidate[4] == plan["id"], "weekly origin candidate")
    _weekly_require(candidate[9] == provenance.get("candidate_hash"),
                    "weekly origin candidate hash")
    input_row = connection.execute(
        "SELECT profile_id, source_kind, source_id, weekly_plan_id, "
        "weekly_draft_id, source_revision, dependency_hash, task_type "
        "FROM local_ai_inputs WHERE id=?", (provenance.get("input_id"),)
    ).fetchone()
    _weekly_require(
        input_row is not None and input_row[0] == profile_id
        and input_row[1] == "weekly_plan" and input_row[2] == plan["id"]
        and input_row[3] == plan["id"]
        and input_row[6] == provenance.get("dependency_hash"),
        "weekly origin input",
    )
    input_draft = connection.execute(
        "SELECT version FROM local_weekly_plan_contents "
        "WHERE weekly_plan_id=? AND id=?", (plan["id"], input_row[4])
    ).fetchone()
    _weekly_require(input_draft is not None and input_draft[0] == input_row[5],
                    "weekly origin input draft")
    execution = connection.execute(
        "SELECT task_id, profile_id, source_kind, source_id, weekly_plan_id, "
        "input_id, contract_version FROM local_ai_executions WHERE id=?",
        (provenance.get("execution_id"),),
    ).fetchone()
    _weekly_require(
        execution is not None and execution[1] == profile_id
        and execution[2] == "weekly_plan" and execution[3] == plan["id"]
        and execution[4] == plan["id"] and execution[5] == provenance.get("input_id")
        and execution[6] == provenance.get("contract_version"),
        "weekly origin execution",
    )
    _weekly_require(
        provenance.get("adopted_draft_id") == origin_id
        and provenance.get("adopted_draft_version") == origin_version
        and provenance.get("adopter_profile_id") == profile_id,
        "weekly origin draft/owner",
    )

def _weekly_validate_adoption_provenance(
    connection: sqlite3.Connection,
    plans: dict[str, dict],
    contents: dict[tuple[str, str], dict],
    candidates: dict[str, tuple],
    plan_id: str,
    target: str,
    provenance: dict,
    *,
    game_scope: str | None = None,
    daily_contents: dict[tuple[str, str], dict] | None = None,
) -> None:
    from app.local import weekly_plan_content

    label = f"weekly provenance {target}"
    if game_scope is not None:
        label = f"{label}.{game_scope}"
    _weekly_require(isinstance(provenance, dict), label)
    origin_id = provenance.get("adopted_draft_id")
    origin = contents.get((plan_id, origin_id)) if isinstance(origin_id, str) else None
    _weekly_require(
        origin is not None
        and origin["version"] == provenance.get("adopted_draft_version"),
        f"{label} draft",
    )
    origin_provenance = origin["content"].get("ai_provenance") or {}
    if game_scope is None:
        origin_value = origin_provenance.get(target)
    else:
        scopes = origin_provenance.get(
            weekly_plan_content.SCOPED_GAMES_PROVENANCE_KEY
        ) or {}
        origin_value = scopes.get(game_scope) if isinstance(scopes, dict) else None
    _weekly_require(origin_value is not None, f"{label} origin")
    for immutable_key in _ADOPTION_IMMUTABLE:
        _weekly_require(
            provenance.get(immutable_key) == origin_value.get(immutable_key),
            f"{label} immutable {immutable_key}",
        )
    _weekly_ai_origin_chain(
        connection, plans[plan_id], candidates, origin_value, origin_id,
        provenance.get("adopted_draft_version"),
    )
    _weekly_reconstruct_adoption(
        connection, plans, contents, candidates, origin_value,
        origin_id, provenance.get("adopted_draft_version"), target,
        game_scope=game_scope,
        daily_contents=daily_contents,
    )
    candidate = candidates.get(provenance.get("candidate_id"))
    _weekly_require(
        candidate is not None and candidate[1] == plans[plan_id]["profile_id"]
        and candidate[4] == plan_id, f"{label} candidate",
    )
    adoption = connection.execute(
        "SELECT 1 FROM local_weekly_plan_ai_adoption "
        "WHERE draft_id=? AND target_key=? AND candidate_id=?",
        (origin_id, target, provenance.get("candidate_id")),
    ).fetchone()
    _weekly_require(adoption is not None, f"{label} adoption")


def _weekly_ai_provenance(connection: sqlite3.Connection, plans: dict[str, dict],
                          contents: dict[tuple[str, str], dict],
                          candidates: dict[str, tuple],
                          *,
                          daily_contents: dict[tuple[str, str], dict] | None = None) -> None:
    from app.local import weekly_plan_content
    for (plan_id, content_id), item in contents.items():
        body = item["content"]
        if body.get("schema_version") != 2:
            continue
        for target, key in (
            ("games", "games"), ("key_week_focus", "key_week_focus"),
            ("environment_setup", "environment_setup"),
            ("habit_culture", "habit_culture"),
            ("home_cooperation", "home_cooperation"),
        ):
            provenance = (body.get("ai_provenance") or {}).get(target)
            if provenance is None:
                continue
            _weekly_validate_adoption_provenance(
                connection, plans, contents, candidates, plan_id, target,
                provenance,
                daily_contents=daily_contents,
            )
        scoped = (body.get("ai_provenance") or {}).get(
            weekly_plan_content.SCOPED_GAMES_PROVENANCE_KEY
        )
        if scoped is not None:
            from app.local import weekly_ai_contracts
            _weekly_require(isinstance(scoped, dict), "weekly provenance game_scopes")
            for scope, provenance in scoped.items():
                _weekly_require(
                    scope in weekly_ai_contracts.GAME_SCOPES,
                    "weekly provenance game_scope",
                )
                _weekly_validate_adoption_provenance(
                    connection, plans, contents, candidates, plan_id, "games",
                    provenance, game_scope=scope,
                    daily_contents=daily_contents,
                )
        materials = body.get("materials_provenance")
        if materials is not None:
            origin_id = materials.get("adopted_draft_id")
            origin = contents.get((plan_id, origin_id)) if isinstance(origin_id, str) else None
            _weekly_require(
                origin is not None
                and origin["version"] == materials.get("adopted_draft_version"),
                "weekly materials provenance draft",
            )
            origin_materials = origin["content"].get("materials_provenance")
            _weekly_require(origin_materials is not None,
                            "weekly materials provenance origin")
            origin_candidate = candidates.get(origin_materials.get("candidate_id"))
            _weekly_require(origin_candidate is not None,
                            "weekly materials candidate")
            material_input = connection.execute(
                "SELECT dependencies_json FROM local_ai_inputs WHERE id=?",
                (origin_materials.get("input_id"),),
            ).fetchone()
            _weekly_require(material_input is not None, "weekly materials input")
            from app.local import weekly_ai_inputs, weekly_materials
            material_raw = _weekly_json(
                origin_candidate[10], "weekly materials candidate value"
            )
            material_deps = _weekly_json(
                material_input[0], "weekly materials dependencies"
            )
            material_manifest = weekly_ai_inputs.server_manifest_from_dependencies(
                material_deps
            )
            try:
                material_items = weekly_materials.materialize_materials_items(
                    material_raw.get("items"), server_manifest=material_manifest
                )
            except Exception as exc:  # noqa: BLE001 - pure evidence refusal
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID", "备份数据库材料证据无法规范化"
                ) from exc
            _weekly_require(
                _weekly_canonical(material_items)
                == _weekly_canonical(origin_materials.get("items")),
                "weekly materials candidate evidence",
            )
            for key in _MATERIAL_IMMUTABLE:
                _weekly_require(materials.get(key) == origin_materials.get(key),
                                f"weekly materials provenance immutable {key}")
            _weekly_ai_origin_chain(connection, plans[plan_id], candidates,
                                    origin_materials, origin_id,
                                    materials.get("adopted_draft_version"))
            _weekly_reconstruct_adoption(
                connection, plans, contents, candidates, origin_materials,
                origin_id, materials.get("adopted_draft_version"), "materials",
                daily_contents=daily_contents,
            )
            candidate = candidates.get(materials.get("candidate_id"))
            _weekly_require(
                candidate is not None and candidate[1] == plans[plan_id]["profile_id"]
                and candidate[4] == plan_id, "weekly materials provenance candidate",
            )
            adoption = connection.execute(
                "SELECT 1 FROM local_weekly_plan_ai_adoption "
                "WHERE draft_id=? AND target_key='materials' AND candidate_id=?",
                (origin_id, materials.get("candidate_id")),
            ).fetchone()
            _weekly_require(adoption is not None, "weekly materials provenance adoption")

def _weekly_ai_adoptions(connection: sqlite3.Connection, plans: dict[str, dict],
                         contents: dict[tuple[str, str], dict],
                         candidates: dict[str, tuple]) -> list[tuple]:
    rows = connection.execute(
        "SELECT profile_id, source_kind, weekly_plan_id, draft_id, draft_version, "
        "candidate_id, target_key, before_hash, after_hash, operation_id "
        "FROM local_weekly_plan_ai_adoption"
    ).fetchall()
    for profile_id, source_kind, plan_id, draft_id, draft_version, candidate_id, \
            target_key, before_hash, after_hash, operation_id in rows:
        _weekly_require(
            source_kind == "weekly_plan" and plan_id in plans
            and plans[plan_id]["profile_id"] == profile_id,
            "weekly adoption plan",
        )
        content = contents.get((plan_id, draft_id))
        _weekly_require(content is not None and content["version"] == draft_version,
                        "weekly adoption draft")
        candidate = candidates.get(candidate_id)
        _weekly_require(
            candidate is not None and candidate[1] == profile_id
            and candidate[4] == plan_id, "weekly adoption candidate",
        )
        from app.local import weekly_ai_contracts, weekly_plan_content
        _weekly_require(
            weekly_ai_contracts.target_for_task(candidate[8]) == target_key,
            "weekly adoption candidate target",
        )
        _weekly_require(target_key in _WEEKLY_AI_TARGETS, "weekly adoption target")
        scope = _weekly_input_game_scope(
            connection, candidate[7], label="weekly adoption candidate"
        )
        _weekly_require(
            scope is None
            or (target_key == "games" and candidate[8] == "weekly_games_select"),
            "weekly adoption candidate scope",
        )
        body = content["content"]
        ai_provenance = body.get("ai_provenance")
        if target_key == "games":
            if scope is None:
                adoption_provenance = (
                    ai_provenance.get("games")
                    if isinstance(ai_provenance, Mapping)
                    else None
                )
                provenance_label = "weekly adoption provenance games"
            else:
                scoped = (
                    ai_provenance.get(
                        weekly_plan_content.SCOPED_GAMES_PROVENANCE_KEY
                    )
                    if isinstance(ai_provenance, Mapping)
                    else None
                )
                adoption_provenance = (
                    scoped.get(scope) if isinstance(scoped, Mapping) else None
                )
                provenance_label = "weekly adoption provenance scoped games"
        elif target_key in weekly_plan_content.WEEKLY_COLUMN_KEYS:
            adoption_provenance = (
                ai_provenance.get(target_key)
                if isinstance(ai_provenance, Mapping)
                else None
            )
            provenance_label = "weekly adoption provenance column"
        else:
            adoption_provenance = body.get("materials_provenance")
            provenance_label = "weekly adoption provenance materials"
        _weekly_require(
            isinstance(adoption_provenance, Mapping)
            and adoption_provenance.get("candidate_id") == candidate_id
            and adoption_provenance.get("input_id") == candidate[7]
            and adoption_provenance.get("execution_id") == candidate[6]
            and adoption_provenance.get("contract_version") == candidate[12]
            and adoption_provenance.get("adopter_profile_id") == profile_id
            and adoption_provenance.get("adopted_draft_id") == draft_id
            and adoption_provenance.get("adopted_draft_version") == draft_version,
            provenance_label,
        )
        operation = connection.execute(
            "SELECT operation_kind, result_json, request_id FROM local_ai_operations "
            "WHERE id=? AND profile_id=?", (operation_id, profile_id)
        ).fetchone()
        _weekly_require(operation is not None and operation[0] == "weekly_ai_adopt",
                        "weekly adoption operation")
        _weekly_require(
            isinstance(before_hash, str) and len(before_hash) == 64
            and isinstance(after_hash, str) and len(after_hash) == 64,
            "weekly adoption hash",
        )
        try:
            expected_after = _weekly_target_digest(
                content["content"], target_key, scope
            )
            previous = [
                item for (plan_key, _content_key), item in contents.items()
                if plan_key == plan_id and item["version"] < draft_version
            ]
            expected_before = (
                _weekly_target_digest(
                    max(previous, key=lambda item: item["version"])["content"],
                    target_key,
                    scope,
                )
                if previous else None
            )
            result = _weekly_json(operation[1], "weekly adoption operation result")
        except Exception as exc:  # noqa: BLE001 - pure target refusal
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "备份数据库周计划采用无法规范化"
            ) from exc
        _weekly_require(expected_after == after_hash, "weekly adoption after hash")
        if expected_before is not None:
            _weekly_require(expected_before == before_hash,
                            "weekly adoption before hash")
        _weekly_require(isinstance(result, dict), "weekly adoption result")
        _weekly_require(result.get("operation_id") == operation_id,
                        "weekly adoption result operation")
        _weekly_require(result.get("request_id") == operation[2],
                        "weekly adoption result request")
        _weekly_require(result.get("status") == "committed",
                        "weekly adoption result status")
        _weekly_require(result.get("weekly_plan_id") == plan_id,
                        "weekly adoption result plan")
        draft = result.get("draft")
        _weekly_require(
            isinstance(draft, dict) and draft.get("id") == draft_id
            and draft.get("version") == draft_version
            and draft.get("content_hash") == content["hash"],
            "weekly adoption result draft",
        )
        selections = result.get("selections")
        _weekly_require(isinstance(selections, list), "weekly adoption selections")
        _weekly_require(
            any(isinstance(item, dict) and item.get("target") == target_key
                and item.get("candidate_id") == candidate_id for item in selections),
            "weekly adoption result selection",
        )
    return rows


_WEEKLY_AI_SAVED_INPUT_TASKS = frozenset(
    {"weekly_environment_setup", "weekly_materials_generate"}
)


def _weekly_input_schema_allowed(task_type: Any, version: Any) -> bool:
    """Local AI input/candidate schema versions allowed for one weekly task."""
    if type(version) is not int or version not in (1, 2):
        return False
    if task_type not in _WEEKLY_AI_TASKS:
        return False
    return version == 1 or task_type in _WEEKLY_AI_SAVED_INPUT_TASKS


def _weekly_ai_candidates(connection: sqlite3.Connection, plans: dict[str, dict],
                          tasks: dict[str, tuple],
                          executions: dict[str, tuple]) -> dict[str, tuple]:
    candidates = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, profile_id, source_kind, source_id, weekly_plan_id, "
            "task_id, execution_id, input_id, task_type, candidate_hash, "
            "raw_candidate_json, schema_version, contract_version "
            "FROM local_ai_candidates WHERE source_kind='weekly_plan'"
        ).fetchall()
    }
    for candidate_id, profile_id, source_kind, source_id, plan_id, task_id, \
            execution_id, input_id, task_type, candidate_hash, raw_candidate_json, \
            schema_version, contract_version in candidates.values():
        _weekly_require(
            source_kind == "weekly_plan" and source_id == plan_id
            and plan_id in plans and plans[plan_id]["profile_id"] == profile_id,
            "weekly candidate plan",
        )
        _weekly_require(
            task_id in tasks and execution_id in executions,
            "weekly candidate chain",
        )
        _weekly_require(
            executions[execution_id][1] == task_id
            and executions[execution_id][2] == profile_id
            and executions[execution_id][3] == "weekly_plan"
            and executions[execution_id][4] == plan_id
            and executions[execution_id][5] == plan_id
            and executions[execution_id][6] == input_id
            and executions[execution_id][7] == task_type
            and executions[execution_id][8] == contract_version
            and tasks[task_id][1] == profile_id
            and tasks[task_id][4] == plan_id
            and tasks[task_id][5] == input_id
            and tasks[task_id][6] == task_type,
            "weekly candidate identity",
        )
        _weekly_require(isinstance(candidate_hash, str) and len(candidate_hash) == 64,
                        "weekly candidate hash")
        try:
            from app.local import weekly_ai_contracts
            contract_ok = weekly_ai_contracts.supports_prompt_contract(
                task_type, contract_version)
        except Exception:  # noqa: BLE001 - unknown/invalid contract is unsafe
            contract_ok = False
        _weekly_require(contract_ok, "weekly candidate contract")
        input_row = connection.execute(
            "SELECT profile_id, weekly_plan_id, input_schema_version, task_type, "
            "dependencies_json FROM local_ai_inputs WHERE id=?",
            (input_id,),
        ).fetchone()
        _weekly_require(input_row is not None, "weekly candidate input")
        input_profile_id, input_plan_id, input_schema_version, \
            input_task_type, dependencies_json = input_row
        _weekly_require(
            input_profile_id == profile_id
            and input_plan_id == plan_id
            and input_task_type == task_type,
            "weekly candidate input",
        )
        _weekly_require(
            _weekly_input_schema_allowed(task_type, input_schema_version),
            "weekly candidate input version",
        )
        _weekly_require(
            _weekly_input_schema_allowed(task_type, schema_version)
            and schema_version == input_schema_version,
            "weekly candidate schema",
        )
        try:
            from app.local import weekly_ai_contracts, weekly_ai_inputs
            dependencies = _weekly_json(
                dependencies_json, "weekly candidate dependencies"
            )
            manifest = weekly_ai_inputs.server_manifest_from_dependencies(
                dependencies
            )
            raw_value = _weekly_json(raw_candidate_json, "weekly candidate value")
            validated = weekly_ai_contracts.validate_stored_candidate(
                task_type, raw_value, server_manifest=manifest
            )
            expected = weekly_ai_contracts.candidate_hash(validated)
        except Exception as exc:  # noqa: BLE001 - pure contract refusal
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "备份数据库周计划候选无法规范化"
            ) from exc
        _weekly_require(
            type(manifest.get("schema_version")) is int
            and manifest.get("schema_version") == schema_version
            and manifest.get("task_type") == task_type,
            "weekly candidate manifest schema",
        )
        _weekly_require(_weekly_canonical(validated) == _weekly_canonical(raw_value),
                        "weekly candidate normalized value")
        _weekly_require(expected == candidate_hash, "weekly candidate normalized hash")
    return candidates

def _weekly_ai_executions(connection: sqlite3.Connection, plans: dict[str, dict],
                          tasks: dict[str, tuple]) -> dict[str, tuple]:
    executions = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, task_id, profile_id, source_kind, source_id, weekly_plan_id, "
            "input_id, task_type, contract_version FROM local_ai_executions "
            "WHERE source_kind='weekly_plan'"
        ).fetchall()
    }
    for execution_id, task_id, profile_id, source_kind, source_id, plan_id, \
            input_id, task_type, contract_version in executions.values():
        _weekly_require(
            source_kind == "weekly_plan" and source_id == plan_id
            and plan_id in plans and plans[plan_id]["profile_id"] == profile_id
            and task_id in tasks and input_id == tasks[task_id][5],
            "weekly execution chain",
        )
        _weekly_require(
            tasks[task_id][1] == profile_id and tasks[task_id][4] == plan_id
            and tasks[task_id][6] == task_type,
            "weekly execution task identity",
        )
    for task_id, task in tasks.items():
        pointer = task[7] if len(task) > 7 else None
        if pointer is not None:
            execution = executions.get(pointer)
            _weekly_require(execution is not None, "weekly task execution")
            _weekly_require(
                execution[1] == task_id and execution[2] == task[1]
                and execution[4] == task[4] and execution[6] == task[5],
                "weekly task execution identity",
            )
    return executions

def _weekly_inner_contract_field_path(
    exc: BaseException,
) -> str | None:
    try:
        from app.local import weekly_ai_contracts
    except Exception:  # noqa: BLE001 - diagnostic helper never masks error
        return None
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if (
            isinstance(current, weekly_ai_contracts.WeeklyAIContractError)
            and current.field_path == "dependencies.selected"
        ):
            return current.field_path
        current = current.__cause__
    return None


def _weekly_input_validation_error(
    exc: BaseException, *, task_type: str, draft_version: int
) -> BackupValidationError:
    error = BackupValidationError(
        "BACKUP_DB_LOGICAL_INVALID", "备份数据库周计划输入无法规范化"
    )
    if _weekly_inner_contract_field_path(exc) == "dependencies.selected":
        error.weekly_diagnostic = {
            "task_type": task_type,
            "draft_version": draft_version,
            "field_path": "dependencies.selected",
        }
    return error


def _weekly_ai_inputs(connection: sqlite3.Connection, plans: dict[str, dict],
                      contents: dict[tuple[str, str], dict],
                      *,
                      daily_contents: dict[tuple[str, str], dict] | None = None) -> dict[str, tuple]:
    tasks = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, profile_id, source_kind, source_id, weekly_plan_id, "
            "input_id, task_type, current_execution_id FROM local_ai_tasks "
            "WHERE source_kind='weekly_plan'"
        ).fetchall()
    }
    inputs = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, profile_id, source_kind, source_id, weekly_plan_id, "
            "weekly_draft_id, source_revision, create_operation_id, task_type, "
            "payload_json, dependencies_json, dependency_hash, target_hashes_json, "
            "input_schema_version FROM local_ai_inputs WHERE source_kind='weekly_plan'"
        ).fetchall()
    }
    for input_id, profile_id, source_kind, source_id, plan_id, draft_id, \
            source_revision, operation_id, task_type, payload_json, \
            dependencies_json, dependency_hash, target_hashes_json, input_schema_version \
            in inputs.values():
        _weekly_require(source_kind == "weekly_plan", "weekly input source")
        _weekly_require(source_id == plan_id and plan_id in plans, "weekly input plan")
        plan = plans.get(plan_id)
        _weekly_require(plan is not None and plan["profile_id"] == profile_id,
                        "weekly input profile")
        content = contents.get((plan_id, draft_id))
        _weekly_require(content is not None and content["version"] == source_revision,
                        "weekly input draft")
        _weekly_require(task_type in _WEEKLY_AI_TASKS, "weekly input task type")
        _weekly_require(
            _weekly_input_schema_allowed(task_type, input_schema_version),
            "weekly input schema",
        )
        linked = [task for task in tasks.values() if task[5] == input_id]
        _weekly_require(bool(linked), "weekly input task")
        for task in linked:
            _weekly_require(
                task[1] == profile_id and task[2] == "weekly_plan"
                and task[3] == plan_id and task[4] == plan_id
                and task[6] == task_type, "weekly task identity",
            )
        operation = connection.execute(
            "SELECT operation_kind, result_json, request_id "
            "FROM local_ai_operations WHERE id=? AND profile_id=?",
            (operation_id, profile_id),
        ).fetchone()
        _weekly_require(operation is not None, "weekly input operation")
        operation_kind, operation_result_json, operation_request_id = operation
        expected_operation_kind = {
            "weekly_games_select": "weekly_ai_games_create",
            "weekly_materials_generate": "weekly_ai_materials_create",
            "weekly_key_week_focus": "weekly_ai_columns_create",
            "weekly_environment_setup": "weekly_ai_columns_create",
            "weekly_habit_culture": "weekly_ai_columns_create",
            "weekly_home_cooperation": "weekly_ai_columns_create",
        }.get(task_type)
        _weekly_require(
            operation_kind in _WEEKLY_AI_CREATE_KINDS
            and operation_kind == expected_operation_kind,
            "weekly input operation kind",
        )
        operation_result = _weekly_json(
            operation_result_json, "weekly input operation result"
        )
        _weekly_require(
            isinstance(operation_result, dict)
            and operation_result.get("request_id") == operation_request_id
            and operation_result.get("operation_kind") == operation_kind
            and operation_result.get("weekly_plan_id") == plan_id,
            "weekly input operation result",
        )
        operation_draft = operation_result.get("draft")
        _weekly_require(
            isinstance(operation_draft, dict)
            and operation_draft.get("id") == draft_id
            and operation_draft.get("version") == source_revision,
            "weekly input operation draft",
        )
        operation_tasks = operation_result.get("tasks")
        _weekly_require(isinstance(operation_tasks, list),
                        "weekly input operation tasks")
        from app.local import weekly_ai_contracts
        seen_operation_tasks: set[tuple[str, str]] = set()
        for entry in operation_tasks:
            _weekly_require(
                isinstance(entry, Mapping)
                and isinstance(entry.get("task_id"), str)
                and isinstance(entry.get("target"), str),
                "weekly input operation task",
            )
            key = (entry["task_id"], entry["target"])
            _weekly_require(key not in seen_operation_tasks,
                            "weekly input operation task")
            seen_operation_tasks.add(key)
            operation_task = tasks.get(entry["task_id"])
            _weekly_require(
                operation_task is not None
                and operation_task[1] == profile_id
                and operation_task[2] == "weekly_plan"
                and operation_task[3] == plan_id
                and operation_task[4] == plan_id
                and operation_task[6] in _WEEKLY_AI_TASKS
                and weekly_ai_contracts.TASK_TARGETS.get(operation_task[6])
                == entry["target"],
                "weekly input operation task",
            )
            operation_input = inputs.get(operation_task[5])
            _weekly_require(
                operation_input is not None
                and operation_input[1] == profile_id
                and operation_input[2] == "weekly_plan"
                and operation_input[3] == plan_id
                and operation_input[4] == plan_id
                and operation_input[5] == draft_id
                and operation_input[6] == source_revision
                and operation_input[7] == operation_id
                and operation_input[8] == operation_task[6],
                "weekly input operation task",
            )
        for task in linked:
            _weekly_require(
                (task[0], weekly_ai_contracts.TASK_TARGETS.get(task[6]))
                in seen_operation_tasks,
                "weekly input operation task",
            )
        try:
            from app.local import weekly_ai_inputs
            dependencies = _weekly_json(dependencies_json, "weekly input dependencies")
            payload = _weekly_json(payload_json, "weekly input payload")
            target_hashes = _weekly_json(target_hashes_json, "weekly target hashes")
            standby = weekly_ai_inputs.build_business_dependency_view(dependencies)
            expected_dependency = weekly_ai_inputs.dependency_hash(dependencies)
            expected_manifest = weekly_ai_inputs.server_manifest_from_dependencies(
                dependencies
            )
            _weekly_require(
                type(expected_manifest.get("schema_version")) is int
                and expected_manifest.get("schema_version") == input_schema_version
                and expected_manifest.get("task_type") == task_type,
                "weekly input manifest schema",
            )
            target = weekly_ai_contracts.target_for_task(task_type)
            plan_identity = {
                "weekly_plan_id": plan_id,
                "draft_id": draft_id,
                "draft_version": source_revision,
                "content_hash": content["hash"],
                "profile_id": plan["profile_id"],
                "class_id": plan["class_id"],
                "term_id": plan["term_id"],
                "week_anchor_date": plan["anchor"],
                "week_number": plan["week_number"],
            }
            projected = weekly_ai_inputs.validate_stored_weekly_input(
                task_type, payload, dependencies, content["content"],
                plan_identity=plan_identity,
                daily_contents=daily_contents,
                input_schema_version=input_schema_version,
            )
            expected_target = projected.target_hashes.get(target)
        except Exception as exc:  # noqa: BLE001 - pure contract refusal
            error = _weekly_input_validation_error(
                exc, task_type=task_type, draft_version=source_revision
            )
            raise error from exc
        _weekly_require(isinstance(standby, dict), "weekly input dependencies")
        _weekly_require(expected_dependency == dependency_hash, "weekly input hash")
        _weekly_require(isinstance(expected_manifest, dict), "weekly input manifest")
        _weekly_require(isinstance(payload, dict), "weekly input payload")
        _weekly_require(
            isinstance(target_hashes, dict)
            and set(target_hashes) == {target}
            and target_hashes[target] == expected_target,
            "weekly input target hashes",
        )
        _weekly_require(projected.dependency_hash == dependency_hash,
                        "weekly input stored hash")
        _weekly_require(projected.target_hashes == target_hashes,
                        "weekly input stored target hashes")
        _weekly_require(_weekly_canonical(projected.payload) == _weekly_canonical(payload),
                        "weekly input stored payload")
    return tasks


def _listening_ai_chain(connection: sqlite3.Connection) -> None:
    """Validate typed listening AI source, frozen evidence, candidates and ledger."""
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if "local_listening_ai_adoption" not in tables:
        return
    from app.local import listening_ai_contracts, listening_templates
    from app.local.prompt_bundles import canonical_json

    def digest(value: Any) -> str:
        return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()

    def require(condition: Any, label: str) -> None:
        if not condition:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", f"备份数据库{label}校验失败"
            )

    input_rows = connection.execute(
        "SELECT id, profile_id, source_id, listening_record_id, listening_domain, "
        "listening_group_id, task_type, input_schema_version, payload_json, "
        "dependencies_json, dependency_hash, target_hashes_json, create_operation_id "
        "FROM local_ai_inputs WHERE source_kind='one_to_one_listening'"
    ).fetchall()
    inputs = {row[0]: row for row in input_rows}
    for row in input_rows:
        require(
            row[2] == row[3]
            and (
                (row[6] == "listening_note_draft" and row[5] is not None)
                or (
                    row[6] in (
                        "listening_domain_evaluate",
                        "listening_group_notes",
                        "listening_goal_suggest",
                    )
                    and row[5] is None
                )
            ),
            "倾听输入归属",
        )
        try:
            payload = json.loads(row[8])
            deps = json.loads(row[9])
            targets = json.loads(row[11])
        except (TypeError, ValueError):
            require(False, "倾听输入 JSON")
        try:
            listening_ai_contracts.validate_input(row[6], payload)
        except Exception:
            require(False, "倾听输入合同")
        require(
            isinstance(deps, dict)
            and deps.get("wire_schema_version") == 1
            and deps.get("record_id") == row[3]
            and deps.get("domain") == row[4]
            and deps.get("group_id") == row[5]
            and isinstance(targets, dict)
            and isinstance(row[10], str)
            and len(row[10]) == 64,
            "倾听输入依赖",
        )
        photos = deps.get("photos")
        require(isinstance(photos, list), "倾听输入图片")
        require(
            len(photos) <= (1 if row[6] == "listening_note_draft" else 3),
            "倾听输入图片数",
        )
        is_group_material = row[6] in (
            "listening_group_notes",
            "listening_goal_suggest",
        )
        payload_groups = (
            list(payload.get("groups") or []) if is_group_material else []
        )
        photo_by_position: dict[int, Any] = {}
        if is_group_material:
            positions = []
            for group in payload_groups:
                require(
                    isinstance(group, dict)
                    and isinstance(group.get("position"), int)
                    and not isinstance(group.get("position"), bool),
                    "倾听输入冻结图位",
                )
                positions.append(int(group["position"]))
            require(
                positions == sorted(set(positions))
                and 1 <= len(positions) <= 3,
                "倾听输入冻结图位",
            )
            require(
                deps.get("group_positions") == positions,
                "倾听输入冻结图位",
            )
            photo_by_position = {
                int(item.get("position")): item
                for item in photos
                if isinstance(item, dict)
                and isinstance(item.get("position"), int)
                and not isinstance(item.get("position"), bool)
            }
            if row[6] == "listening_group_notes":
                require(len(photos) == len(positions), "倾听输入图片数")
                require(
                    set(photo_by_position) == set(positions),
                    "倾听输入冻结图位",
                )
            else:
                require(len(photos) <= len(positions), "倾听输入图片数")
                require(
                    set(photo_by_position).issubset(set(positions)),
                    "倾听输入冻结图位",
                )
        expected_dep = digest(
            {
                "payload": payload,
                "photos": [
                    {
                        "group_id": item.get("group_id"),
                        "position": item.get("position"),
                        "work_hash": item.get("work_hash"),
                    }
                    for item in photos
                ],
            }
        )
        require(expected_dep == row[10], "倾听依赖散列")
        if row[5] is not None:
            group = connection.execute(
                "SELECT record_id, domain, position FROM local_listening_photo_groups "
                "WHERE id=?",
                (row[5],),
            ).fetchone()
            require(
                group is not None
                and group[0] == row[3]
                and group[1] == row[4]
                and group[2] == payload.get("group_position"),
                "倾听输入小组归属",
            )
        for item in photos:
            require(
                isinstance(item, dict)
                and isinstance(item.get("asset_id"), str)
                and isinstance(item.get("source_hash"), str)
                and (row[5] is None or item.get("group_id") == row[5]),
                "倾听输入图片归属",
            )
            if row[6] in (
                "listening_group_notes",
                "listening_goal_suggest",
            ):
                group_id = item.get("group_id")
                require(
                    isinstance(group_id, str) and bool(group_id),
                    "倾听历史小组身份",
                )
                group = connection.execute(
                    "SELECT record_id, domain FROM local_listening_photo_groups "
                    "WHERE id=?",
                    (group_id,),
                ).fetchone()
                require(
                    group is not None
                    and group[0] == row[3]
                    and group[1] == row[4],
                    "倾听历史小组身份",
                )
            asset = connection.execute(
                "SELECT record_id, content_hash FROM local_listening_assets WHERE id=?",
                (item.get("asset_id"),),
            ).fetchone()
            require(
                asset is not None
                and asset[0] == row[3]
                and asset[1] == item.get("source_hash"),
                "倾听历史图片散列",
            )
        try:
            template = listening_templates.get_template(
                str(payload.get("grade")), row[4], str(payload.get("template_version"))
            )
        except Exception:
            require(False, "倾听模板")
        require(template.sha256 == payload.get("template_sha256"), "倾听模板散列")
        item_ids = [item.item_id for item in template.items]
        if row[6] == "listening_note_draft":
            expected_targets = {"listening_text"}
        elif row[6] == "listening_domain_evaluate":
            expected_targets = {
                "overall_evaluation",
                "support_strategy",
                *item_ids,
            }
        elif row[6] == "listening_group_notes":
            expected_targets = {
                listening_ai_contracts.group_note_target_key(
                    row[4], int(group["position"])
                )
                for group in payload_groups
            }
        else:
            expected_targets = {"goal"}
        require(
            set(targets) == expected_targets
            and all(isinstance(value, str) and len(value) == 64 for value in targets.values()),
            "倾听目标散列",
        )
        if row[6] == "listening_group_notes":
            for group in payload_groups:
                target = listening_ai_contracts.group_note_target_key(
                    row[4], int(group["position"])
                )
                expected = listening_ai_contracts.value_hash(
                    (group.get("listening_text") or "").strip()
                )
                require(
                    targets.get(target) == expected,
                    "倾听目标散列来源",
                )
        if row[6] == "listening_goal_suggest":
            require(
                targets.get("goal")
                == listening_ai_contracts.value_hash(
                    (payload.get("goal") or "").strip()
                ),
                "倾听目标散列来源",
            )
        if row[6] == "listening_domain_evaluate":
            require(
                [item.get("item_id") for item in payload.get("items") or []]
                == item_ids,
                "倾听领域项目集",
            )
        if row[6] == "listening_note_draft":
            wire_photos = [payload.get("photo")]
        elif row[6] == "listening_domain_evaluate":
            wire_photos = [
                group.get("photo") for group in payload.get("groups") or []
            ]
        else:
            wire_photos = [group.get("photo") for group in payload_groups]
        require(
            sorted(item.get("work_hash") for item in wire_photos if item is not None)
            == sorted(item.get("work_hash") for item in photos),
            "倾听输入图片散列",
        )
        if row[6] == "listening_group_notes":
            for group in payload_groups:
                photo = group.get("photo")
                dependency = photo_by_position.get(int(group["position"]))
                require(
                    isinstance(photo, dict)
                    and dependency is not None
                    and photo.get("work_hash") == dependency.get("work_hash"),
                    "倾听输入图片散列",
                )
        if row[6] == "listening_goal_suggest":
            for group in payload_groups:
                photo = group.get("photo")
                if photo is None:
                    continue
                dependency = photo_by_position.get(int(group["position"]))
                require(
                    isinstance(photo, dict)
                    and dependency is not None
                    and photo.get("work_hash") == dependency.get("work_hash"),
                    "倾听输入图片散列",
                )
    tasks = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, profile_id, source_id, listening_record_id, listening_domain, "
            "listening_group_id, input_id, task_type, status, current_execution_id "
            "FROM local_ai_tasks WHERE source_kind='one_to_one_listening'"
        ).fetchall()
    }
    for row in tasks.values():
        inp = inputs.get(row[6])
        require(
            inp is not None
            and inp[1] == row[1]
            and inp[2] == row[2] == row[3]
            and inp[4] == row[4]
            and inp[5] == row[5]
            and inp[6] == row[7],
            "倾听任务输入",
        )
    executions = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, task_id, profile_id, source_id, listening_record_id, "
            "listening_domain, listening_group_id, input_id, task_type, generation, "
            "state, contract_version, default_revision, personal_revision "
            "FROM local_ai_executions WHERE source_kind='one_to_one_listening'"
        ).fetchall()
    }
    for row in executions.values():
        task = tasks.get(row[1])
        require(
            task is not None
            and task[1] == row[2]
            and task[2] == row[3] == row[4]
            and task[4] == row[5]
            and task[5] == row[6]
            and task[6] == row[7]
            and task[7] == row[8],
            "倾听执行归属",
        )
    candidates = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, profile_id, execution_id, task_id, source_id, "
            "listening_record_id, listening_domain, listening_group_id, input_id, "
            "task_type, contract_version, raw_candidate_json, candidate_hash "
            "FROM local_ai_candidates WHERE source_kind='one_to_one_listening'"
        ).fetchall()
    }
    for row in candidates.values():
        task = tasks.get(row[3])
        execution = executions.get(row[2])
        require(
            task is not None
            and execution is not None
            and task[1] == row[1]
            and task[2] == row[4] == row[5]
            and task[4] == row[6]
            and task[5] == row[7]
            and task[6] == row[8]
            and task[7] == row[9],
            "倾听候选归属",
        )
        inp = inputs.get(row[8])
        require(inp is not None, "倾听候选输入")
        expected_positions = None
        if row[9] == "listening_group_notes":
            try:
                payload = json.loads(inp[8])
                expected_positions = tuple(
                    int(group["position"])
                    for group in payload.get("groups") or []
                )
            except (TypeError, ValueError, KeyError):
                require(False, "倾听候选冻结图位")
        try:
            raw = json.loads(row[11])
            validated = listening_ai_contracts.validate_candidate(
                row[9],
                raw,
                expected_positions=expected_positions,
            )
        except Exception:
            require(False, "倾听候选合同")
        require(digest(raw) == row[12], "倾听候选散列")
        if row[9] == "listening_domain_evaluate":
            payload = json.loads(inp[8])
            expected_ids = [item.get("item_id") for item in payload.get("items") or []]
            actual_ids = [item.get("item_id") for item in validated.get("items") or []]
            require(
                len(actual_ids) == len(set(actual_ids))
                and set(actual_ids) == set(expected_ids)
                and len(actual_ids) == len(expected_ids),
                "倾听候选项目集",
            )
    adoption_rows = connection.execute(
        "SELECT id, profile_id, record_id, domain, group_id, scope_key, target_key, "
        "candidate_id, input_id, before_hash, after_hash, revision_before, "
        "revision_after, operation_id FROM local_listening_ai_adoption "
        "ORDER BY record_id, domain, scope_key, target_key, revision_after"
    ).fetchall()
    by_target: dict[tuple[str, str, str, str], list[Any]] = {}
    for row in adoption_rows:
        candidate = candidates.get(row[7])
        require(candidate is not None, "倾听采用归属")
        expected_scope = (
            "__group_notes__"
            if candidate[9] == "listening_group_notes"
            else row[4] if row[4] is not None else "__domain__"
        )
        require(
            candidate[1] == row[1]
            and candidate[4] == row[2]
            and candidate[5] == row[2]
            and candidate[6] == row[3]
            and candidate[7] == row[4]
            and candidate[8] == row[8]
            and len(row[9]) == 64
            and len(row[10]) == 64
            and type(row[11]) is int
            and type(row[12]) is int
            and row[11] >= 1
            and row[12] >= row[11]
            and row[5] == expected_scope,
            "倾听采用归属",
        )
        operation = connection.execute(
            "SELECT operation_kind, result_json FROM local_ai_operations "
            "WHERE profile_id=? AND id=?",
            (row[1], row[13]),
        ).fetchone()
        require(operation is not None, "倾听采用操作")
        require(operation[0] == "listening_ai_adopt", "倾听采用操作类型")
        try:
            result = json.loads(operation[1])
        except (TypeError, ValueError):
            require(False, "倾听采用回执 JSON")
        require(
            result.get("listening_record_id") == row[2]
            and result.get("domain") == row[3]
            and result.get("group_id") == row[4]
            and result.get("revision_after") == row[12],
            "倾听采用回执绑定",
        )
        adopted_values = {
            str(item.get("target")): item for item in result.get("adopted") or []
        }
        require(row[6] in adopted_values, "倾听采用目标回执")
        value = adopted_values[row[6]]
        expected_hash = listening_ai_contracts.value_hash(
            value.get("value") if "value" in value else value.get("stars")
        )
        require(expected_hash == row[10], "倾听采用值散列")
        if candidate[9] == "listening_group_notes":
            position = value.get("position")
            group_id = value.get("group_id")
            text = value.get("value")
            require(
                isinstance(position, int)
                and not isinstance(position, bool)
                and 0 <= position <= 2
                and isinstance(group_id, str)
                and bool(group_id)
                and isinstance(text, str)
                and row[6]
                == listening_ai_contracts.group_note_target_key(
                    row[3], position
                ),
                "倾听采用图位回执",
            )
            frozen_input = inputs.get(row[8])
            require(frozen_input is not None, "倾听采用图位回执")
            try:
                frozen_payload = json.loads(frozen_input[8])
                frozen_deps = json.loads(frozen_input[9])
                frozen_targets = json.loads(frozen_input[11])
            except (TypeError, ValueError):
                require(False, "倾听采用图位回执")
            frozen_groups = [
                item
                for item in frozen_deps.get("photos") or []
                if isinstance(item, dict)
                and item.get("position") == position
                and item.get("group_id") == group_id
            ]
            require(
                len(frozen_groups) == 1,
                "倾听采用图位小组",
            )
            frozen_payload_groups = [
                item
                for item in frozen_payload.get("groups") or []
                if isinstance(item, dict)
                and item.get("position") == position
            ]
            require(
                len(frozen_payload_groups) == 1,
                "倾听采用冻结图位",
            )
            frozen_text = (
                frozen_payload_groups[0].get("listening_text") or ""
            ).strip()
            require(
                row[9] == frozen_targets.get(row[6])
                == listening_ai_contracts.value_hash(frozen_text),
                "倾听采用历史目标散列",
            )
            group = connection.execute(
                "SELECT record_id, domain FROM local_listening_photo_groups "
                "WHERE id=?",
                (group_id,),
            ).fetchone()
            require(
                group is not None
                and group[0] == row[2]
                and group[1] == row[3],
                "倾听采用小组归属",
            )
            updates = result.get("group_updates")
            require(
                isinstance(updates, list)
                and any(
                    isinstance(update, dict)
                    and update.get("target") == row[6]
                    and update.get("position") == position
                    and update.get("group_id") == group_id
                    and update.get("value") == text
                    for update in updates
                ),
                "倾听采用图位回执",
            )
        elif candidate[9] == "listening_goal_suggest":
            text = value.get("value")
            require(
                row[6] == "goal" and isinstance(text, str),
                "倾听目标回执",
            )
            frozen_input = inputs.get(row[8])
            require(frozen_input is not None, "倾听目标回执")
            try:
                frozen_payload = json.loads(frozen_input[8])
                frozen_targets = json.loads(frozen_input[11])
            except (TypeError, ValueError):
                require(False, "倾听目标回执")
            frozen_goal = (frozen_payload.get("goal") or "").strip()
            require(
                row[9] == frozen_targets.get("goal")
                == listening_ai_contracts.value_hash(frozen_goal),
                "倾听目标历史散列",
            )
        else:
            by_target.setdefault(
                (row[2], row[3], row[5], row[6]), []
            ).append(row)
    for rows in by_target.values():
        rows.sort(key=lambda item: item[12])
        input_row = inputs.get(rows[0][8])
        target_hashes = json.loads(input_row[11])
        require(
            rows[0][9] == target_hashes.get(rows[0][6]),
            "倾听采用前向链",
        )
        for previous, current in zip(rows, rows[1:]):
            require(current[9] == previous[10], "倾听采用后向链")

def _weekly_ai_chain(connection: sqlite3.Connection, plans: dict[str, dict],
                     contents: dict[tuple[str, str], dict],
                     daily_contents: dict[tuple[str, str], dict] | None = None) -> None:
    tables = {
        str(row[0]) for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if "local_weekly_plan_ai_adoption" not in tables:
        return
    tasks = _weekly_ai_inputs(
        connection, plans, contents, daily_contents=daily_contents
    )
    executions = _weekly_ai_executions(connection, plans, tasks)
    candidates = _weekly_ai_candidates(connection, plans, tasks, executions)
    _weekly_ai_adoptions(connection, plans, contents, candidates)
    _weekly_ai_provenance(
        connection, plans, contents, candidates,
        daily_contents=daily_contents,
    )

_ADOPTION_IMMUTABLE = (
    "candidate_id", "candidate_hash", "input_id", "execution_id",
    "contract_version", "dependency_hash", "adopted_draft_id",
    "adopted_draft_version", "adopter_profile_id", "adopted_at",
    "adopted_value", "adopted_value_hash", "basis",
)
_MATERIAL_IMMUTABLE = (
    "candidate_id", "candidate_hash", "input_id", "execution_id",
    "contract_version", "dependency_hash", "basis", "basis_hash", "items",
    "original_text", "adopter_profile_id", "adopted_draft_id",
    "adopted_draft_version", "adopted_at",
)
_WEEKLY_AI_TASKS = (
    "weekly_games_select", "weekly_key_week_focus",
    "weekly_environment_setup", "weekly_habit_culture",
    "weekly_home_cooperation", "weekly_materials_generate",
)
_WEEKLY_AI_CREATE_KINDS = (
    "weekly_ai_games_create", "weekly_ai_columns_create",
    "weekly_ai_materials_create",
)
_WEEKLY_AI_TARGETS = (
    "games", "key_week_focus", "environment_setup",
    "habit_culture", "home_cooperation", "materials",
)

def _history_content_hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _record_history_checks(connection: sqlite3.Connection) -> None:
    """Validate retained listening/curriculum history rows.

    A retained snapshot must parse as an object, hash to its stored content
    hash and carry its own record/version identity, and a retained curriculum
    linkage document must be null or a valid document mapping; a backup that
    fails any of these is refused rather than restored with unreadable
    history.  Rows are streamed through the SQLite cursor: a multi-year
    snapshot set is never materialized in memory during validation.
    """
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if "local_listening_record_versions" in tables:
        asset_ids: dict[str, set[str]] = {}
        asset_owners: dict[str, str] = {}
        if "local_listening_assets" in tables:
            for asset_record_id, asset_id in connection.execute(
                "SELECT record_id, id FROM local_listening_assets"
            ):
                owner = str(asset_record_id)
                key = str(asset_id)
                asset_ids.setdefault(owner, set()).add(key)
                asset_owners[key] = owner
        rows = connection.execute(
            "SELECT record_id, version, content_json, content_hash "
            "FROM local_listening_record_versions"
        )
        try:
            for record_id, version, content_json, content_hash in rows:
                try:
                    content = json.loads(content_json)
                    parsed_hash = _history_content_hash(content)
                except (TypeError, ValueError):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听历史内容不可解析",
                    ) from None
                if (
                    not isinstance(content, dict)
                    or not isinstance(version, int)
                    or version < 1
                    or content.get("record_id") != record_id
                    or content.get("revision") != version
                    or not isinstance(content_hash, str)
                    or not _HEX64.match(content_hash)
                    or parsed_hash != content_hash
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听历史版本内容不合法",
                    )
                record_key = str(record_id)
                record_assets = asset_ids.get(record_key, set())
                domains = content.get("domains")
                rotations = content.get("rotations")
                if not isinstance(domains, list) or not isinstance(rotations, dict):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听历史资源引用不合法",
                    )
                for domain in domains:
                    if not isinstance(domain, dict):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听历史资源引用不合法",
                        )
                    groups = domain.get("groups")
                    if not isinstance(groups, list):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听历史资源引用不合法",
                        )
                    for group in groups:
                        if not isinstance(group, dict):
                            raise BackupValidationError(
                                "BACKUP_DB_LOGICAL_INVALID",
                                "备份数据库倾听历史资源引用不合法",
                            )
                        asset_id = group.get("asset_id")
                        if asset_id is not None and (
                            not isinstance(asset_id, str)
                            or asset_id not in record_assets
                        ):
                            raise BackupValidationError(
                                "BACKUP_DB_LOGICAL_INVALID",
                                "备份数据库倾听历史照片引用缺失",
                            )
                for asset_id, quarter in rotations.items():
                    if (
                        not isinstance(asset_id, str)
                        or type(quarter) is not int
                        or quarter not in (0, 1, 2, 3)
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听历史旋转引用不合法",
                        )
                    if asset_id in record_assets:
                        continue
                    # ``rotations`` snapshots every asset row present at that
                    # revision, not only photos currently bound to a group.
                    # Historical rows may retain a valid unused direction key
                    # after a legacy writer removed that unreferenced asset.
                    # Real group bindings were checked above and must still
                    # resolve to this record's live assets; unused keys must
                    # be structurally valid and must never name another
                    # record's asset.
                    if (
                        _OPAQUE_ID.fullmatch(asset_id) is None
                        or asset_owners.get(asset_id, record_key) != record_key
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听历史旋转引用不合法",
                        )
        finally:
            rows.close()
    if "local_curriculum_deliberation_versions" in tables:
        from app.local import curriculum_content

        rows = connection.execute(
            "SELECT record_id, version, content_json, content_hash, "
            "document_json FROM local_curriculum_deliberation_versions"
        )
        try:
            for (
                record_id,
                version,
                content_json,
                content_hash,
                document_json,
            ) in rows:
                try:
                    content = json.loads(content_json)
                    parsed_hash = _history_content_hash(content)
                except (TypeError, ValueError):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库课程审议历史内容不可解析",
                    ) from None
                if (
                    not isinstance(content, dict)
                    or not isinstance(version, int)
                    or version < 1
                    or not isinstance(content_hash, str)
                    or not _HEX64.match(content_hash)
                    or parsed_hash != content_hash
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库课程审议历史版本内容不合法",
                    )
                if document_json is not None:
                    # The linkage document is part of the full read-only
                    # snapshot: an unparsable or non-object retained document
                    # is not a readable full version and refuses the backup.
                    try:
                        document = json.loads(document_json)
                        curriculum_content.normalize_document(document)
                    except (LocalError, TypeError, ValueError):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库课程审议历史文档不合法",
                        ) from None
        finally:
            rows.close()


def _listening_checks(connection: sqlite3.Connection) -> None:
    """Validate listening ownership, templates, groups, stars and paths.

    This is deliberately more than resource enumeration: a backup whose
    listening tables have a missing domain/group, an unknown template item or
    a path that does not match its record/asset identity must be refused.
    """
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "local_listening_records" not in tables:
            return
        from app.local import listening_templates

        records = connection.execute(
            "SELECT id, profile_id, class_id, term_id, grade, child_name, "
            "revision FROM local_listening_records"
        ).fetchall()
        record_meta: dict[str, dict[str, Any]] = {}
        domain_meta: dict[tuple[str, str], dict[str, Any]] = {}
        group_meta: dict[tuple[str, str], dict[str, int]] = {}
        asset_meta: dict[str, dict[str, dict[str, Any]]] = {}
        for (
            record_id,
            profile_id,
            class_id,
            term_id,
            grade,
            child_name,
            revision,
        ) in records:
            if (
                grade not in listening_templates.GRADES
                or not isinstance(child_name, str)
                or not 1 <= len(child_name) <= 80
                or type(revision) is not int
                or revision < 1
            ):
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听记录字段不合法",
                )
            record_meta[record_id] = {
                "profile_id": profile_id,
                "class_id": class_id,
                "term_id": term_id,
                "grade": grade,
                "child_name": child_name,
                "revision": revision,
            }
            domain_rows = connection.execute(
                "SELECT domain, template_version, template_sha256 "
                "FROM local_listening_domains WHERE record_id = ?",
                (record_id,),
            ).fetchall()
            if len(domain_rows) != 5 or {
                row[0] for row in domain_rows
            } != set(listening_templates.DOMAINS):
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听领域不完整",
                )
            for domain, template_version, template_sha in domain_rows:
                try:
                    template = listening_templates.get_template(
                        grade, domain, template_version
                    )
                except LocalError as exc:
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听模板不可用",
                    ) from exc
                if template.sha256 != template_sha:
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听模板散列不一致",
                    )
                domain_meta[(record_id, domain)] = {
                    "version": template_version,
                    "sha256": template_sha,
                }
                groups = connection.execute(
                    "SELECT id, position, work_date_text, listening_text, "
                    "asset_id FROM local_listening_photo_groups "
                    "WHERE record_id = ? AND domain = ?",
                    (record_id, domain),
                ).fetchall()
                if len(groups) != 3:
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听图文组数量不合法",
                    )
                group_ids: set[str] = set()
                positions: list[int] = []
                for (
                    group_id,
                    position,
                    work_date_text,
                    listening_text,
                    asset_id,
                ) in groups:
                    if group_id in group_ids:
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听图文组重复",
                        )
                    group_ids.add(group_id)
                    if (
                        type(position) is not int
                        or position not in (0, 1, 2)
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听图文组位置不合法",
                        )
                    positions.append(position)
                    if work_date_text is not None and len(work_date_text) > 120:
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听作品日期过长",
                        )
                    if listening_text is not None and len(listening_text) > 20000:
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听正文过长",
                        )
                    if asset_id is not None:
                        asset = connection.execute(
                            "SELECT id FROM local_listening_assets "
                            "WHERE record_id = ? AND id = ?",
                            (record_id, asset_id),
                        ).fetchone()
                        if asset is None:
                            raise BackupValidationError(
                                "BACKUP_DB_LOGICAL_INVALID",
                                "备份数据库倾听照片归属不合法",
                            )
                if sorted(positions) != [0, 1, 2]:
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听图文组顺序不合法",
                    )
                group_meta[(record_id, domain)] = {
                    row[0]: row[1] for row in groups
                }
                choices = connection.execute(
                    "SELECT item_id, stars FROM local_listening_evaluation_choices "
                    "WHERE record_id = ? AND domain = ?",
                    (record_id, domain),
                ).fetchall()
                expected_items = {item.item_id for item in template.items}
                if (
                    len(choices) != len(expected_items)
                    or {row[0] for row in choices} != expected_items
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听评价项不完整",
                    )
                for item_id, stars in choices:
                    if stars is not None and (
                        type(stars) is not int or stars not in (1, 2, 3)
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听星级不合法",
                        )
            assets = connection.execute(
                "SELECT id, relative_path, content_hash, byte_size, width, "
                "height, orientation, mime_type, rotation_quarters "
                "FROM local_listening_assets "
                "WHERE record_id = ?",
                (record_id,),
            ).fetchall()
            for (
                asset_id,
                relative_path,
                content_hash,
                byte_size,
                width,
                height,
                orientation,
                mime_type,
                rotation_quarters,
            ) in assets:
                prefix = (
                    f"observations/assets/listening/{record_id}/{asset_id}/"
                    "original."
                )
                if not isinstance(relative_path, str) or not relative_path.startswith(
                    prefix
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片路径不合法",
                    )
                extension = relative_path[len(prefix):]
                if extension not in ("jpg", "png", "webp", "gif", "bmp"):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片扩展名不合法",
                    )
                if (
                    not isinstance(content_hash, str)
                    or _HEX64.fullmatch(content_hash) is None
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片散列不合法",
                    )
                if (
                    type(byte_size) is not int
                    or byte_size < 0
                    or type(width) is not int
                    or width < 1
                    or type(height) is not int
                    or height < 1
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片尺寸不合法",
                    )
                if orientation is not None and (
                    type(orientation) is not int or orientation not in range(1, 9)
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片方向不合法",
                    )
                if (
                    type(rotation_quarters) is not int
                    or rotation_quarters not in (0, 1, 2, 3)
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片旋转不合法",
                    )
                if mime_type not in (
                    "image/jpeg",
                    "image/png",
                    "image/webp",
                    "image/gif",
                    "image/bmp",
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片格式不合法",
                    )
                asset_meta.setdefault(record_id, {})[asset_id] = {
                    "content_hash": content_hash,
                    "byte_size": byte_size,
                    "width": width,
                    "height": height,
                    "orientation": orientation,
                    "mime_type": mime_type,
                    "rotation_quarters": rotation_quarters,
                }

        # Operation receipts are the retry identity.  A forged result that
        # names another same-name record (or a domain/group/asset that does
        # not belong to the receipt's record) must not survive restore, or a
        # same request id could replay the wrong child's data.
        known_kinds = {
            "listening_create",
            "listening_record_patch",
            "listening_domain_save",
            "listening_asset_import",
            "listening_asset_remove",
            # Teacher feedback #39 batch publish: several targets in one
            # operation, each with its own domain/group/asset identity.
            "listening_asset_batch_import",
            # Manual display rotation: changes only rotation_quarters on one
            # existing asset, never the stored original bytes.
            "listening_asset_rotate",
            "listening_photo_reorder",
        }
        operations = connection.execute(
            "SELECT id, profile_id, request_id, operation_kind, record_id, "
            "request_fingerprint, status, result_json FROM "
            "local_listening_operations"
        ).fetchall()
        for (
            operation_id,
            profile_id,
            request_id,
            operation_kind,
            record_id,
            request_fingerprint,
            status,
            result_json,
        ) in operations:
            if (
                not isinstance(request_id, str)
                or not 1 <= len(request_id) <= 36
                or not isinstance(request_fingerprint, str)
                or _HEX64.fullmatch(request_fingerprint) is None
                or status != "committed"
                or operation_kind not in known_kinds
                or not isinstance(record_id, str)
                or record_id not in record_meta
            ):
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听回执字段不合法",
                )
            meta = record_meta[record_id]
            if meta["profile_id"] != profile_id:
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听回执档案归属不合法",
                )
            try:
                result = (
                    json.loads(result_json)
                    if isinstance(result_json, (str, bytes, bytearray))
                    else result_json
                )
            except (ValueError, UnicodeDecodeError) as exc:
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听回执 JSON 不合法",
                ) from exc
            if not isinstance(result, dict):
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听回执结果不合法",
                )
            if result.get("record_id") != record_id:
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听回执记录身份不匹配",
                )
            result_revision = result.get("revision")
            if (
                type(result_revision) is not int
                or result_revision < 1
                or result_revision > meta["revision"]
            ):
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听回执修订不合法",
                )
            if "changed" in result and not isinstance(result["changed"], bool):
                raise BackupValidationError(
                    "BACKUP_DB_LOGICAL_INVALID",
                    "备份数据库倾听回执 changed 不合法",
                )
            if operation_kind == "listening_create":
                if (
                    result_revision != 1
                    or result.get("class_id") != meta["class_id"]
                    or result.get("term_id") != meta["term_id"]
                    or result.get("grade") != meta["grade"]
                    or not isinstance(result.get("child_name"), str)
                    or not 1 <= len(result["child_name"]) <= 80
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听新建回执身份不匹配",
                    )
                templates = result.get("templates")
                if not isinstance(templates, dict) or set(templates) != set(
                    listening_templates.DOMAINS
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听新建回执模板不完整",
                    )
                for domain, template_entry in templates.items():
                    expected = domain_meta.get((record_id, domain))
                    if (
                        not isinstance(template_entry, dict)
                        or template_entry.get("version")
                        != (expected or {}).get("version")
                        or template_entry.get("sha256")
                        != (expected or {}).get("sha256")
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听新建回执模板不匹配",
                        )
            elif operation_kind == "listening_record_patch":
                if (
                    not isinstance(result.get("child_name"), str)
                    or not 1 <= len(result["child_name"]) <= 80
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听改名回执不合法",
                    )
            elif operation_kind == "listening_domain_save":
                if result.get("domain") not in listening_templates.DOMAINS:
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听领域保存回执领域不合法",
                    )
                if (
                    record_id,
                    result["domain"],
                ) not in domain_meta:
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听领域保存回执归属不合法",
                    )
            elif operation_kind == "listening_asset_import":
                domain = result.get("domain")
                group_id = result.get("group_id")
                asset_id = result.get("asset_id")
                if (
                    domain not in listening_templates.DOMAINS
                    or not isinstance(group_id, str)
                    or group_id not in group_meta.get((record_id, domain), {})
                    or not isinstance(asset_id, str)
                    or asset_id not in asset_meta.get(record_id, {})
                    or result.get("content_hash")
                    != asset_meta[record_id][asset_id]["content_hash"]
                    or (
                        result.get("old_asset_id") is not None
                        and result.get("old_asset_id")
                        not in asset_meta.get(record_id, {})
                    )
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片导入回执归属不合法",
                    )
            elif operation_kind == "listening_asset_remove":
                domain = result.get("domain")
                group_id = result.get("group_id")
                if (
                    domain not in listening_templates.DOMAINS
                    or not isinstance(group_id, str)
                    or group_id not in group_meta.get((record_id, domain), {})
                    or result.get("asset_id") is not None
                    or (
                        result.get("old_asset_id") is not None
                        and result.get("old_asset_id")
                        not in asset_meta.get(record_id, {})
                    )
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听照片移除回执归属不合法",
                    )
            elif operation_kind == "listening_asset_batch_import":
                # One batch publishes 1-15 photos in one transaction.  Every
                # item must name a group of its own domain on this record, must
                # point at an asset that belongs to this record, and must agree
                # with that asset's stored hash and dimensions.  A forged item
                # that borrows another record's asset or group is refused, and
                # so is a batch that silently replaces an occupied slot
                # (``old_asset_id`` is always None in the write path).
                items = result.get("items")
                visited_groups: set[str] = set()
                visited_assets: set[str] = set()
                if (
                    not isinstance(items, list)
                    or not 1 <= len(items) <= 15
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听批量回执项不合法",
                    )
                for entry in items:
                    if not isinstance(entry, dict):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听批量回执项不合法",
                        )
                    domain = entry.get("domain")
                    group_id = entry.get("group_id")
                    asset_id = entry.get("asset_id")
                    if (
                        domain not in listening_templates.DOMAINS
                        or not isinstance(group_id, str)
                        or not isinstance(asset_id, str)
                        or asset_id not in asset_meta.get(record_id, {})
                        or group_id not in group_meta.get((record_id, domain), {})
                        or group_id in visited_groups
                        or asset_id in visited_assets
                        or entry.get("old_asset_id") is not None
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听批量回执归属不合法",
                        )
                    asset = asset_meta[record_id][asset_id]
                    if (
                        entry.get("content_hash") != asset["content_hash"]
                        or entry.get("byte_size") != asset["byte_size"]
                        or entry.get("width") != asset["width"]
                        or entry.get("height") != asset["height"]
                        or entry.get("orientation") != asset["orientation"]
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听批量回执归属不合法",
                        )
                    visited_groups.add(group_id)
                    visited_assets.add(asset_id)
                    if entry.get("format") not in (
                        "jpeg",
                        "png",
                        "webp",
                        "gif",
                        "bmp",
                    ):
                        raise BackupValidationError(
                            "BACKUP_DB_LOGICAL_INVALID",
                            "备份数据库倾听批量回执格式不合法",
                        )
                checksum = result.get("batch_checksum")
                if (
                    not isinstance(checksum, str)
                    or _HEX64.fullmatch(checksum) is None
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听批量回执摘要不合法",
                    )
            elif operation_kind == "listening_asset_rotate":
                # A rotation receipt changes only the display quarter-turns of
                # one existing asset of this record.  The receipt records the
                # value at that moment, so a later rotation legitimately makes
                # it differ from the asset's current value: only the stable
                # facts (ownership, EXIF orientation, legal 0-3 quarter
                # turns) are bound here.
                domain = result.get("domain")
                group_id = result.get("group_id")
                asset_id = result.get("asset_id")
                asset = asset_meta.get(record_id, {}).get(asset_id)
                old_rotation = result.get("old_rotation_quarters")
                new_rotation = result.get("rotation_quarters")
                if (
                    domain not in listening_templates.DOMAINS
                    or not isinstance(group_id, str)
                    or group_id not in group_meta.get((record_id, domain), {})
                    or asset is None
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听旋转回执归属不合法",
                    )
                if (
                    result.get("orientation") != asset["orientation"]
                    or type(old_rotation) is not int
                    or old_rotation not in (0, 1, 2, 3)
                    or type(new_rotation) is not int
                    or new_rotation not in (0, 1, 2, 3)
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听旋转回执取值不合法",
                    )
            elif operation_kind == "listening_photo_reorder":
                domain = result.get("domain")
                group_ids = result.get("group_ids")
                expected_groups = group_meta.get((record_id, domain))
                if (
                    domain not in listening_templates.DOMAINS
                    or expected_groups is None
                    or not isinstance(group_ids, list)
                    or len(group_ids) != 3
                    or any(not isinstance(item, str) for item in group_ids)
                    or len(set(group_ids)) != 3
                    or set(group_ids) != set(expected_groups)
                ):
                    raise BackupValidationError(
                        "BACKUP_DB_LOGICAL_INVALID",
                        "备份数据库倾听排序回执归属不合法",
                    )
    except BackupValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 - controlled backup refusal
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库倾听校验失败"
        ) from exc


def _activity_domain_checks(
    connection: sqlite3.Connection,
    daily_contents: dict[tuple[str, str], dict],
) -> dict[tuple[str, str, str, int, str], str]:
    """Bind every cached domain label to its successful frozen judgement.

    The cache is a derived convenience row, never independent business truth:
    its title must be the exact saved daily title, and its domain must equal
    the immutable candidate produced by the succeeded task/input/execution for
    that very daily content version.
    """
    from app.local import weekly_activity_domain_contracts as contracts

    try:
        rows = connection.execute(
            "SELECT id, profile_id, daily_plan_id, content_id, content_version, "
            "title, domain, candidate_id, source_revision "
            "FROM local_activity_domain_judgement"
        ).fetchall()
    except sqlite3.Error as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库活动领域缓存无法读取"
        ) from exc

    cache: dict[tuple[str, str, str, int, str], str] = {}
    for cache_id, profile_id, daily_plan_id, content_id, content_version, \
            title, domain, candidate_id, source_revision in rows:
        label = f"activity domain cache {cache_id}"
        _weekly_require(isinstance(title, str), f"{label} title")
        _weekly_require(
            isinstance(domain, str) and domain in contracts.DOMAINS,
            f"{label} domain",
        )
        _weekly_require(
            isinstance(candidate_id, str) and bool(candidate_id),
            f"{label} candidate",
        )
        _weekly_require(
            type(content_version) is int and content_version >= 1
            and type(source_revision) is int
            and source_revision == content_version,
            f"{label} version",
        )
        daily = daily_contents.get((daily_plan_id, content_id))
        _weekly_require(
            daily is not None and daily["version"] == content_version,
            f"{label} daily content",
        )
        _weekly_require(
            daily["profile_id"] == profile_id,
            f"{label} daily owner",
        )
        activity = daily["adopted"].get("group_activity") or {}
        from app.local import weekly_plan_sources

        raw_title = contracts.domain_cache_title(activity.get("theme"))
        projected_title = contracts.domain_cache_title(
            weekly_plan_sources.activity_title_for_week(activity.get("theme"))
        )
        _weekly_require(
            bool(raw_title)
            and title in {raw_title, projected_title},
            f"{label} daily title",
        )
        # A cached judgement only exists for a title that lacked its domain.
        _weekly_require(
            contracts.explicit_domain(title) is None,
            f"{label} explicit domain",
        )
        candidate = connection.execute(
            "SELECT profile_id, source_kind, source_id, daily_plan_id, input_id, "
            "task_id, execution_id, task_type, raw_candidate_json, "
            "candidate_hash, schema_version, contract_version "
            "FROM local_ai_candidates WHERE id=?",
            (candidate_id,),
        ).fetchone()
        _weekly_require(candidate is not None, f"{label} candidate row")
        (
            candidate_profile, candidate_source_kind, candidate_source_id,
            candidate_daily_plan_id, input_id, task_id, execution_id,
            candidate_task_type, raw_candidate_json, candidate_hash,
            candidate_schema_version, candidate_contract_version,
        ) = candidate
        _weekly_require(
            candidate_profile == profile_id
            and candidate_source_kind == "daily_plan"
            and candidate_source_id == daily_plan_id
            and candidate_daily_plan_id == daily_plan_id
            and candidate_task_type == contracts.TASK_TYPE,
            f"{label} candidate binding",
        )
        _weekly_require(
            candidate_schema_version == contracts.INPUT_SCHEMA_VERSION,
            f"{label} candidate schema",
        )
        task = connection.execute(
            "SELECT profile_id, source_kind, source_id, daily_plan_id, "
            "task_type, input_id, status, current_execution_id, generation "
            "FROM local_ai_tasks WHERE id=?",
            (task_id,),
        ).fetchone()
        _weekly_require(task is not None, f"{label} task row")
        (
            task_profile, task_source_kind, task_source_id, task_daily_plan_id,
            task_type, task_input_id, task_status, current_execution_id,
            task_generation,
        ) = task
        _weekly_require(
            task_profile == profile_id and task_source_kind == "daily_plan"
            and task_source_id == daily_plan_id
            and task_daily_plan_id == daily_plan_id
            and task_type == contracts.TASK_TYPE
            and task_input_id == input_id
            and task_status == "succeeded"
            and current_execution_id == execution_id,
            f"{label} succeeded task",
        )
        execution = connection.execute(
            "SELECT task_id, profile_id, source_kind, source_id, daily_plan_id, "
            "input_id, task_type, state, contract_version, generation "
            "FROM local_ai_executions WHERE id=?",
            (execution_id,),
        ).fetchone()
        _weekly_require(execution is not None, f"{label} execution row")
        (
            execution_task_id, execution_profile, execution_source_kind,
            execution_source_id, execution_daily_plan_id, execution_input_id,
            execution_task_type, execution_state, execution_contract_version,
            execution_generation,
        ) = execution
        _weekly_require(
            execution_task_id == task_id and execution_profile == profile_id
            and execution_source_kind == "daily_plan"
            and execution_source_id == daily_plan_id
            and execution_daily_plan_id == daily_plan_id
            and execution_input_id == input_id
            and execution_task_type == contracts.TASK_TYPE
            and execution_state == "succeeded"
            and execution_contract_version == candidate_contract_version
            and type(execution_generation) is int
            and execution_generation >= 1
            and task_generation == execution_generation,
            f"{label} succeeded execution",
        )
        input_row = connection.execute(
            "SELECT profile_id, source_kind, source_id, daily_plan_id, "
            "content_id, content_version, task_type, target_grade, "
            "input_schema_version, payload_json, dependencies_json, "
            "dependency_hash, target_hashes_json, create_operation_id, "
            "source_revision FROM local_ai_inputs WHERE id=?",
            (input_id,),
        ).fetchone()
        _weekly_require(input_row is not None, f"{label} input row")
        (
            input_profile, input_source_kind, input_source_id,
            input_daily_plan_id, input_content_id, input_content_version,
            input_task_type, input_grade, input_schema_version, payload_json,
            dependencies_json, dependency_hash, target_hashes_json,
            create_operation_id, input_source_revision,
        ) = input_row
        _weekly_require(
            input_profile == profile_id and input_source_kind == "daily_plan"
            and input_source_id == daily_plan_id
            and input_daily_plan_id == daily_plan_id
            and input_content_id == content_id
            and input_content_version == content_version
            and input_task_type == contracts.TASK_TYPE
            and input_schema_version == contracts.INPUT_SCHEMA_VERSION
            and create_operation_id is None
            and input_source_revision is None,
            f"{label} input binding",
        )
        try:
            payload = contracts.validate_input(
                _weekly_json(payload_json, f"{label} payload")
            )
            dependencies = _weekly_json(
                dependencies_json, f"{label} dependencies"
            )
            target_hashes = _weekly_json(
                target_hashes_json, f"{label} target hashes"
            )
            raw_candidate = _weekly_json(
                raw_candidate_json, f"{label} candidate"
            )
            validated = contracts.validate_candidate(raw_candidate)
            expected_context = contracts.validate_input(
                {
                    "title": title,
                    "objectives": activity.get("objectives"),
                    "process": activity.get("process"),
                    "grade": input_grade,
                }
            )
        except Exception as exc:  # noqa: BLE001 - pure contract refusal
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID",
                "备份数据库活动领域缓存无法规范化",
            ) from exc
        _weekly_require(
            isinstance(dependencies, dict)
            and _weekly_canonical(dependencies) == _weekly_canonical(payload)
            and dependency_hash == _weekly_hash(dependencies),
            f"{label} dependencies",
        )
        _weekly_require(
            isinstance(target_hashes, dict) and target_hashes == {},
            f"{label} target hashes",
        )
        _weekly_require(
            _weekly_canonical(payload) == _weekly_canonical(expected_context),
            f"{label} input context",
        )
        _weekly_require(
            _weekly_canonical(validated) == _weekly_canonical(raw_candidate)
            and validated["domain"] == domain
            and candidate_hash == _weekly_hash(validated),
            f"{label} candidate domain",
        )
        cache[
            (profile_id, daily_plan_id, content_id, content_version, title)
        ] = domain
    return cache


def _weekly_frozen_domains(
    snapshot: dict,
    plan: dict,
    domain_cache: dict[tuple[str, str, str, int, str], str],
) -> None:
    """A frozen confirmation domain must be backed by its current source cache."""
    from app.local import weekly_activity_domain_contracts as contracts

    by_date = {
        row.get("date"): row
        for row in snapshot["content"].get("deterministic") or []
        if isinstance(row, dict)
    }
    for column in snapshot.get("columns") or []:
        if not isinstance(column, dict):
            continue
        frozen = column.get("group_activity_domain")
        if frozen is None:
            continue
        date_text = column.get("date")
        _weekly_require(
            column.get("day_state") == "teaching",
            "confirmation frozen domain day",
        )
        row = by_date.get(date_text)
        _weekly_require(
            row is not None and row.get("day_state") == "teaching",
            "confirmation frozen domain content",
        )
        override = row.get("override") or {}
        _weekly_require(
            override.get("group_activity_theme") is None,
            "confirmation frozen domain override",
        )
        source = row.get("source")
        _weekly_require(
            isinstance(source, dict),
            "confirmation frozen domain source",
        )
        title = source.get("group_activity_theme")
        _weekly_require(
            isinstance(title, str) and bool(title.strip()),
            "confirmation frozen domain title",
        )
        _weekly_require(
            contracts.explicit_domain(title) is None,
            "confirmation frozen domain explicit title",
        )
        key = (
            plan["profile_id"],
            source.get("daily_plan_id"),
            source.get("content_id"),
            source.get("content_version"),
            contracts.domain_cache_title(title),
        )
        _weekly_require(
            key in domain_cache and domain_cache[key] == frozen,
            "confirmation frozen domain cache",
        )


def _weekly_checks(connection: sqlite3.Connection) -> None:
    """Strict historical weekly validation, including real daily history."""
    daily_contents = _daily_contents(connection)
    domain_cache = _activity_domain_checks(connection, daily_contents)
    try:
        rows = connection.execute(
            "SELECT id, week_anchor_date, term_start_date, term_end_date, "
            "calendar_revision_id, header_json, header_hash, current_draft_id, "
            "current_draft_version, current_confirmed_id, "
            "current_confirmed_version, profile_id, class_id, term_id, "
            "week_number_snapshot FROM local_weekly_plans"
        ).fetchall()
    except sqlite3.Error as exc:
        raise BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库周计划无法读取"
        ) from exc
    plans: dict[str, dict] = {}
    for row in rows:
        plan_id = row[0]
        header = _weekly_json(row[5], f"plan {plan_id} header")
        _weekly_require(isinstance(header, dict), "plan header")
        _weekly_require(_weekly_hash(header) == row[6], "plan header hash")
        plans[plan_id] = {
            "id": plan_id,
            "anchor": row[1],
            "term_start": row[2],
            "term_end": row[3],
            "revision": row[4],
            "draft_id": row[7],
            "draft_version": row[8],
            "confirmed_id": row[9],
            "confirmed_version": row[10],
            "profile_id": row[11],
            "class_id": row[12],
            "term_id": row[13],
            "week_number": row[14],
            "header": header,
        }
    contents: dict[tuple[str, str], dict] = {}
    for row in connection.execute(
        "SELECT id, weekly_plan_id, version, schema_version, content_json, "
        "content_hash FROM local_weekly_plan_contents"
    ).fetchall():
        plan_id, content_id, version = row[1], row[0], row[2]
        _weekly_require(plan_id in plans, "content plan")
        plan = plans[plan_id]
        _weekly_require(type(row[3]) is int and row[3] in (1, 2), "content schema_version")
        content = _weekly_content(row[4], row[5], row[3], f"content {content_id}")
        manifest = content["source_manifest"]
        _weekly_require(
            manifest.get("profile_id") == plan["profile_id"]
            and manifest.get("class_id") == plan["class_id"]
            and manifest.get("term_id") == plan["term_id"]
            and manifest.get("week_anchor_date") == plan["anchor"]
            and manifest.get("week_number") == plan["week_number"]
            and manifest.get("header") == plan["header"],
            "source manifest identity",
        )
        contents[(plan_id, content_id)] = {
            "version": version,
            "hash": row[5],
            "content": content,
        }
    # Collect the complete draft/version and receipt history before any source
    # evidence check, then validate each plan's already-grouped versions in
    # ascending order so adjacent-history inheritance is deterministic.
    source_history = _weekly_source_history(connection, plans, contents)
    for plan_id, plan in plans.items():
        versions = source_history["plans"].get(plan_id, {})
        for version in sorted(versions):
            record = versions[version]
            _weekly_validate_sources(
                record["content"],
                plan,
                daily_contents,
                content_id=record["id"],
                content_version=version,
                history=source_history,
            )
    _weekly_ai_chain(connection, plans, contents, daily_contents)
    _listening_ai_chain(connection)
    for plan_id, plan in plans.items():
        _weekly_require(
            (plan_id, plan["draft_id"]) in contents, "current draft pointer"
        )
        _weekly_require(
            contents[(plan_id, plan["draft_id"])]["version"]
            == plan["draft_version"],
            "current draft version",
        )
    confirmations: dict[tuple[str, str], int] = {}
    confirmation_hashes: dict[tuple[str, str], str] = {}
    confirmation_rows: dict[tuple[str, str], dict] = {}
    for row in connection.execute(
        "SELECT id, weekly_plan_id, version, draft_id, draft_version, "
        "schema_version, snapshot_json, snapshot_hash, facts_json, facts_hash "
        "FROM local_weekly_plan_confirmations"
    ).fetchall():
        confirmation_id, plan_id, draft_id, draft_version = (
            row[0], row[1], row[3], row[4]
        )
        _weekly_require(plan_id in plans, "confirmation plan")
        _weekly_require((plan_id, draft_id) in contents, "confirmation draft")
        draft = contents[(plan_id, draft_id)]
        _weekly_require(draft["version"] == draft_version, "confirmation version")
        _weekly_require(row[5] == 1, "confirmation schema_version")
        snapshot = _weekly_json(row[6], f"confirmation {confirmation_id}")
        facts = _weekly_json(row[8], f"confirmation {confirmation_id} facts")
        from app.local import weekly_plan_snapshot

        try:
            snapshot = weekly_plan_snapshot.validate_confirmation_snapshot(snapshot)
        except LocalWeeklyInvalid as exc:
            raise BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID",
                f"备份数据库确认快照不合法：{confirmation_id}",
            ) from exc
        _weekly_require(
            snapshot.get("weekly_plan_id") == plan_id
            and snapshot.get("profile_id") == plans[plan_id]["profile_id"]
            and snapshot.get("class_id") == plans[plan_id]["class_id"]
            and snapshot.get("term_id") == plans[plan_id]["term_id"]
            and snapshot.get("draft_id") == draft_id
            and snapshot.get("draft_version") == draft_version
            and snapshot.get("content") == draft["content"]
            and snapshot.get("content_hash") == draft["hash"]
            and snapshot.get("header") == plans[plan_id]["header"]
            and snapshot.get("creation_context")
            == {
                "week_anchor_date": plans[plan_id]["anchor"],
                "week_number_snapshot": plans[plan_id]["week_number"],
                "term_start": plans[plan_id]["term_start"],
                "term_end": plans[plan_id]["term_end"],
                "calendar_revision_id": plans[plan_id]["revision"],
            },
            "confirmation snapshot identity",
        )
        _weekly_require(snapshot.get("facts") == facts, "confirmation facts copy")
        _weekly_require(_weekly_hash(snapshot) == row[7], "snapshot hash")
        _weekly_require(_weekly_hash(facts) == row[9], "facts hash")
        _weekly_frozen_domains(snapshot, plans[plan_id], domain_cache)
        confirmations[(plan_id, confirmation_id)] = row[2]
        confirmation_hashes[(plan_id, confirmation_id)] = row[7]
        confirmation_rows[(plan_id, confirmation_id)] = {
            "version": row[2],
            "hash": row[7],
            "snapshot": snapshot,
        }
    for (plan_id, confirmation_id), record in confirmation_rows.items():
        snapshot = record["snapshot"]
        source_id = snapshot.get("reissued_from_confirmation_id")
        if source_id is None:
            continue
        source = confirmation_rows.get((plan_id, source_id))
        _weekly_require(
            source is not None
            and source["version"] < record["version"],
            f"confirmation reissue source {confirmation_id}",
        )
        base = {
            key: value
            for key, value in snapshot.items()
            if key not in ("term_name", "reissued_from_confirmation_id")
        }
        source_base = {
            key: value
            for key, value in source["snapshot"].items()
            if key not in ("term_name", "reissued_from_confirmation_id")
        }
        _weekly_require(
            base == source_base,
            f"confirmation reissue snapshot {confirmation_id}",
        )
        if "term_name" in source["snapshot"]:
            _weekly_require(
                snapshot.get("term_name")
                != source["snapshot"].get("term_name"),
                f"confirmation reissue name {confirmation_id}",
            )
    _weekly_ai_chain(connection, plans, contents, daily_contents)
    _listening_ai_chain(connection)
    for plan_id, plan in plans.items():
        if plan["confirmed_id"] is not None:
            _weekly_require(
                (plan_id, plan["confirmed_id"]) in confirmations,
                "current confirmed pointer",
            )
            _weekly_require(
                confirmations[(plan_id, plan["confirmed_id"])]
                == plan["confirmed_version"],
                "current confirmed version",
            )
    for operation in source_history["operations"]:
        operation_id = operation["id"]
        metadata = operation["metadata"]
        plan_id = metadata["weekly_plan_id"]
        if plan_id is not None:
            _weekly_require(plan_id in plans, "operation plan")
            plan = plans[plan_id]
            _weekly_require(
                plan["profile_id"] == operation["profile_id"],
                "operation profile",
            )
            if metadata["draft_id"] is not None:
                _weekly_require(
                    (plan_id, metadata["draft_id"]) in contents
                    and contents[(plan_id, metadata["draft_id"])]["version"]
                    == metadata["draft_version"],
                    "operation draft reference",
                )
            if metadata["confirmation_id"] is not None:
                _weekly_require(
                    (plan_id, metadata["confirmation_id"]) in confirmations
                    and confirmations[
                        (plan_id, metadata["confirmation_id"])
                    ]
                    == metadata["confirmation_version"],
                    "operation confirmation reference",
                )
    for row in connection.execute(
        "SELECT id, profile_id, manifest_json, manifest_hash FROM "
        "local_weekly_export_snapshots"
    ).fetchall():
        manifest = _weekly_json(row[2], f"export snapshot {row[0]}")
        manifest = _weekly_validate_export_manifest(
            manifest,
            contents=contents,
            confirmation_rows=confirmation_rows,
        )
        _weekly_require(manifest.get("profile_id") == row[1], "export profile")
        _weekly_require(_weekly_hash(manifest) == row[3], "export manifest hash")
    for row in connection.execute(
        "SELECT t.id, t.snapshot_id, t.profile_id, s.profile_id "
        "FROM local_weekly_export_tokens t "
        "LEFT JOIN local_weekly_export_snapshots s ON s.id = t.snapshot_id"
    ).fetchall():
        _weekly_require(
            row[3] is not None and row[2] == row[3], "export token profile"
        )
    for row in connection.execute(
        "SELECT a.id, a.snapshot_id, a.profile_id, a.token_id, a.status, "
        "a.byte_size, a.result_hash, t.snapshot_id, t.profile_id "
        "FROM local_weekly_export_attempts a "
        "LEFT JOIN local_weekly_export_tokens t ON t.id = a.token_id"
    ).fetchall():
        _weekly_require(
            row[7] == row[1] and row[8] == row[2], "export attempt token"
        )
        if row[4] == "saved":
            _weekly_require(
                row[5] > 0 and row[6] is not None, "export saved result"
            )
        else:
            _weekly_require(
                row[5] == 0 and row[6] is None, "export non-saved result"
            )

def _inspect_source_database(
    path: Path, *, scratch_dir: Path | None
) -> dict[str, Any]:
    connection = _connect_readonly(path)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise BackupValidationError(
                "BACKUP_DB_INTEGRITY", "备份数据库完整性失败"
            )
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise BackupValidationError(
                "BACKUP_DB_FOREIGN_KEY", "备份数据库外键失败"
            )
        revision = _revision(connection)
        if revision is None:
            raise BackupValidationError(
                "BACKUP_DB_REVISION", "备份数据库版本缺失或不唯一"
            )
        if revision not in _known_revisions():
            raise BackupValidationError(
                "BACKUP_DB_REVISION_UNSUPPORTED", "备份数据库版本未知"
            )
        _validate_schema(connection, revision, scratch_dir)
        _continuity_checks(connection)
        source_continuity = _continuity_point(connection)
        source_snapshot_source = _snapshot_source_point(connection)
        contracts = _ai_contracts(connection)
    finally:
        connection.close()
    size, digest = _file_hash(
        path, limit=backup_format.MAX_DATABASE_BYTES
    )
    return {
        "source_revision": revision,
        "source_bytes": size,
        "source_sha256": digest,
        "source_ai_contracts": contracts,
        "source_continuity": source_continuity,
        "source_snapshot_source": source_snapshot_source,
    }


def inspect_source_database(
    path: Path, *, scratch_dir: Path | None = None
) -> dict[str, Any]:
    """Validate a source database without migrating it."""
    return _inspect_source_database(path, scratch_dir=scratch_dir)


def inspect_protection_source_database(
    path: Path, *, scratch_dir: Path | None = None
) -> dict[str, Any]:
    """Strict source check used only by UP pre-upgrade protection.

    Applies the same integrity, foreign-key, unique-revision, exact canonical
    schema and whole-file hash checks as normal source inspection.  AI
    contracts are read strictly when the verified canonical schema for the
    source revision actually contains ``local_prompt_bundles``.  Revisions
    whose canonical schema has no such table (pre-0004) yield the empty
    contract list from that proven schema, never from a swallowed query error.
    """
    connection = _connect_readonly(path)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise BackupValidationError(
                "BACKUP_DB_INTEGRITY", "备份数据库完整性失败"
            )
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise BackupValidationError(
                "BACKUP_DB_FOREIGN_KEY", "备份数据库外键失败"
            )
        revision = _revision(connection)
        if revision is None:
            raise BackupValidationError(
                "BACKUP_DB_REVISION", "备份数据库版本缺失或不唯一"
            )
        if revision not in _known_revisions():
            raise BackupValidationError(
                "BACKUP_DB_REVISION_UNSUPPORTED", "备份数据库版本未知"
            )
        actual = _schema_snapshot(connection)
        expected = _canonical_schema(revision, scratch_dir)
        if actual != expected:
            raise BackupValidationError(
                "BACKUP_DB_SCHEMA_UNTRUSTED", "备份数据库结构与可信版本不一致"
            )
        _continuity_checks(connection)
        source_continuity = _continuity_point(connection)
        source_snapshot_source = _snapshot_source_point(connection)
        if "local_prompt_bundles" in expected["tables"]:
            contracts = _ai_contracts(connection)
        else:
            contracts = []
    finally:
        connection.close()
    size, digest = _file_hash(
        path, limit=backup_format.MAX_DATABASE_BYTES
    )
    return {
        "source_revision": revision,
        "source_bytes": size,
        "source_sha256": digest,
        "source_ai_contracts": contracts,
        "source_continuity": source_continuity,
        "source_snapshot_source": source_snapshot_source,
    }


def validate_database(
    path: Path,
    *,
    migrate_old: bool,
    require_current: bool = False,
    scratch_dir: Path | None = None,
    target_revision: str | None = None,
) -> dict[str, Any]:
    facts = _inspect_source_database(path, scratch_dir=scratch_dir)
    source_revision = facts["source_revision"]
    head = head_revision()
    if target_revision is None:
        target = head
    else:
        if not isinstance(target_revision, str) or target_revision not in _known_revisions():
            raise BackupValidationError(
                "BACKUP_DB_REVISION_UNSUPPORTED", "目标数据库版本未知"
            )
        if not _revision_is_upgrade_target(target_revision, source_revision):
            raise BackupValidationError(
                "BACKUP_DB_REVISION_UNSUPPORTED", "目标数据库版本不是源版本的升级路径"
            )
        target = target_revision
    if require_current and target != head:
        raise BackupValidationError(
            "BACKUP_DB_REVISION_UNSUPPORTED", "快照数据库不是当前版本"
        )
    if target != head and not migrate_old:
        raise BackupValidationError(
            "BACKUP_DB_REVISION_UNSUPPORTED", "备份数据库版本不是当前版本"
        )
    if source_revision != target:
        if require_current:
            raise BackupValidationError(
                "BACKUP_DB_REVISION_UNSUPPORTED", "快照数据库不是当前版本"
            )
        if not migrate_old:
            raise BackupValidationError(
                "BACKUP_DB_REVISION_UNSUPPORTED", "备份数据库版本不是当前版本"
            )
        try:
            command.upgrade(alembic_config(path), target)
        except Exception as exc:  # noqa: BLE001 - isolated copy migration refusal
            raise BackupValidationError(
                "BACKUP_DB_MIGRATION_FAILED", "旧备份数据库迁移失败"
            ) from exc
        try:
            checkpoint = sqlite3.connect(str(path))
            try:
                checkpoint.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                checkpoint.close()
        except sqlite3.Error as exc:
            raise BackupValidationError(
                "BACKUP_DB_MIGRATION_FAILED", "迁移后数据库检查点失败"
            ) from exc
    connection = _connect_readonly(path)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise BackupValidationError(
                "BACKUP_DB_INTEGRITY", "迁移后数据库完整性失败"
            )
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise BackupValidationError(
                "BACKUP_DB_FOREIGN_KEY", "迁移后数据库外键失败"
            )
        if _revision(connection) != target:
            raise BackupValidationError(
                "BACKUP_DB_REVISION_UNSUPPORTED", "迁移后数据库版本不匹配"
            )
        _validate_schema(connection, target, scratch_dir)
        _continuity_checks(connection)
        target_continuity = _continuity_point(connection)
        target_snapshot_source = _snapshot_source_point(connection)
        _logical_checks(connection)
        _listening_checks(connection)
        _weekly_checks(connection)
        _record_history_checks(connection)
    finally:
        connection.close()
    target_size, target_digest = _file_hash(
        path, limit=backup_format.MAX_DATABASE_BYTES
    )
    facts.update(
        {
            "revision": target,
            "head_revision": head,
            "database_bytes": target_size,
            "database_sha256": target_digest,
            "target_continuity": target_continuity,
            "target_snapshot_source": target_snapshot_source,
        }
    )
    return facts


def safe_relative_path(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 500
        or "\x00" in value
    ):
        raise BackupValidationError("BACKUP_PATH_INVALID", "备份资源路径不合法")
    if (
        value.startswith(("/", "\\"))
        or "\\" in value
        or ":" in value
        or "//" in value
        or value.endswith("/")
    ):
        raise BackupValidationError("BACKUP_PATH_INVALID", "备份资源路径不合法")
    pure = PurePosixPath(value)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        raise BackupValidationError("BACKUP_PATH_INVALID", "备份资源路径不合法")
    if any(len(part) > 255 for part in pure.parts):
        raise BackupValidationError("BACKUP_PATH_INVALID", "备份资源路径不合法")
    if any(part.endswith((".", " ")) for part in pure.parts):
        raise BackupValidationError("BACKUP_PATH_INVALID", "备份资源路径不合法")
    if any(part.split(".", 1)[0].lower() in _DEVICE_NAMES for part in pure.parts):
        raise BackupValidationError("BACKUP_PATH_INVALID", "备份资源路径不合法")
    if not value.startswith("observations/assets/"):
        raise BackupValidationError("BACKUP_PATH_INVALID", "备份资源不在受管目录")
    return pure.as_posix()


def iter_registered_resources(db_path: Path) -> Iterator[dict[str, Any]]:
    connection = _connect_readonly(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        items: list[dict[str, Any]] = []
        if "local_observation_assets" in tables:
            has_derivatives = "local_observation_asset_derivatives" in tables
            sql = """
                SELECT relative_path, 'original' AS kind, observation_id,
                       id AS asset_id, NULL AS derivative_id, content_hash,
                       mime_type, width, height, orientation, byte_size
                  FROM local_observation_assets
            """
            if has_derivatives:
                sql += """
                UNION ALL
                SELECT relative_path, purpose AS kind, observation_id,
                       asset_id, id AS derivative_id, content_hash,
                       mime_type, width, height, NULL AS orientation,
                       NULL AS byte_size
                  FROM local_observation_asset_derivatives
                """
            for row in connection.execute(sql):
                items.append(
                    {
                        "path": row[0],
                        "kind": row[1],
                        "observation_id": row[2],
                        "asset_id": row[3],
                        "derivative_id": row[4],
                        "sha256": row[5],
                        "mime_type": row[6],
                        "width": row[7],
                        "height": row[8],
                        "orientation": row[9],
                        "byte_size": row[10],
                    }
                )
        if "local_listening_assets" in tables:
            for row in connection.execute(
                """
                SELECT relative_path, 'original' AS kind, record_id,
                       id AS asset_id, NULL AS derivative_id, content_hash,
                       mime_type, width, height, orientation, byte_size
                  FROM local_listening_assets
                """
            ):
                items.append(
                    {
                        "owner_kind": "listening",
                        "path": row[0],
                        "kind": row[1],
                        "listening_record_id": row[2],
                        "asset_id": row[3],
                        "derivative_id": row[4],
                        "sha256": row[5],
                        "mime_type": row[6],
                        "width": row[7],
                        "height": row[8],
                        "orientation": row[9],
                        "byte_size": row[10],
                    }
                )
        items.sort(key=lambda item: item["path"])
        seen: set[str] = set()
        folded: set[str] = set()
        prefixes: set[str] = set()
        for item in items:
            path = safe_relative_path(item["path"])
            item["path"] = path
            folded_path = unicodedata.normalize("NFC", path).casefold()
            if path in seen or folded_path in folded:
                raise BackupValidationError(
                    "BACKUP_DB_RESOURCE_DUPLICATE", "备份数据库资源路径重复"
                )
            parts = path.split("/")
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                if prefix in seen:
                    raise BackupValidationError(
                        "BACKUP_DB_RESOURCE_DUPLICATE", "备份数据库资源路径冲突"
                    )
                prefixes.add(prefix)
            if path in prefixes:
                raise BackupValidationError(
                    "BACKUP_DB_RESOURCE_DUPLICATE", "备份数据库资源路径冲突"
                )
            seen.add(path)
            folded.add(folded_path)
            yield item
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Strict manifest parsing / validation
# ---------------------------------------------------------------------------

class _DuplicateKey(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey(key)
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON number: {value}")


def parse_manifest_json(raw: bytes) -> Any:
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > backup_format.MAX_MANIFEST_BYTES:
        raise BackupValidationError("BACKUP_MANIFEST_TOO_LARGE", "备份清单超过上限")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单编码不合法"
        ) from exc
    if text.startswith("\ufeff"):
        raise BackupValidationError("BACKUP_MANIFEST_INVALID", "备份清单不得含 BOM")
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
        )
    except (ValueError, RecursionError) as exc:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单不是严格 JSON"
        ) from exc


def _exact_keys(value: Any, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", f"备份清单字段不合法：{label}"
        )
    return value


def _int(value: Any, *, minimum: int, maximum: int, label: str) -> int:
    if type(value) is not int or value < minimum or value > maximum:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", f"备份清单字段类型或范围不合法：{label}"
        )
    return value


def _str(value: Any, *, minimum: int, maximum: int, label: str) -> str:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", f"备份清单字段类型或长度不合法：{label}"
        )
    if "\x00" in value:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", f"备份清单字段含 NUL：{label}"
        )
    return value


def _hex64(value: Any, label: str) -> str:
    text = _str(value, minimum=64, maximum=64, label=label)
    if not _HEX64.fullmatch(text):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", f"备份清单 hash 不合法：{label}"
        )
    return text


def _validate_manifest_schema(manifest: Any) -> dict[str, Any]:
    # ``ai_portable`` is an optional additive section (2026-11-29): a package
    # carrying the teacher-opted-in, password-sealed AI configuration + key.
    # Old packages simply lack it; when present it is validated strictly by the
    # portable module and the rest of the root schema stays exactly as before.
    required = {
        "format_version",
        "snapshot_id",
        "created_at",
        "app_version",
        "database_revision",
        "ai_contracts",
        "database",
        "resources",
        "counts",
        "source_identity",
    }
    if not isinstance(manifest, dict):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单字段不合法：root"
        )
    extra = set(manifest) - required
    if extra - {"ai_portable"}:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单字段不合法：root"
        )
    if not required.issubset(manifest):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单字段不合法：root"
        )
    if "ai_portable" in manifest:
        from app.local import ai_portable_backup

        ai_portable_backup.validate_section_shape(manifest["ai_portable"])
    if _int(
        manifest["format_version"], minimum=1, maximum=1, label="format_version"
    ) != backup_format.FORMAT_VERSION:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单格式版本不匹配"
        )
    if not _SNAPSHOT_ID.fullmatch(
        _str(manifest["snapshot_id"], minimum=32, maximum=32, label="snapshot_id")
    ):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单 snapshot_id 不合法"
        )
    created = _str(
        manifest["created_at"], minimum=1, maximum=64, label="created_at"
    )
    try:
        parsed = datetime.fromisoformat(created)
    except ValueError as exc:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单 created_at 不合法"
        ) from exc
    if parsed.tzinfo is None:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单 created_at 必须含时区"
        )
    _str(manifest["app_version"], minimum=1, maximum=128, label="app_version")
    _str(
        manifest["database_revision"],
        minimum=1,
        maximum=128,
        label="database_revision",
    )
    contracts = manifest["ai_contracts"]
    if not isinstance(contracts, list) or len(contracts) > 64:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单 AI 契约列表不合法"
        )
    for index, item in enumerate(contracts):
        item = _exact_keys(
            item,
            {"task_type", "contract_version", "default_revision"},
            f"ai_contracts[{index}]",
        )
        _str(item["task_type"], minimum=1, maximum=64, label="task_type")
        _int(
            item["contract_version"],
            minimum=1,
            maximum=2_147_483_647,
            label="contract_version",
        )
        _int(
            item["default_revision"],
            minimum=1,
            maximum=2_147_483_647,
            label="default_revision",
        )
    database = _exact_keys(
        manifest["database"], {"path", "bytes", "sha256"}, "database"
    )
    if database["path"] != backup_format.DATABASE_NAME:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单数据库成员不合法"
        )
    _int(
        database["bytes"],
        minimum=0,
        maximum=backup_format.MAX_DATABASE_BYTES,
        label="database.bytes",
    )
    _hex64(database["sha256"], "database.sha256")
    resources = manifest["resources"]
    if not isinstance(resources, list) or len(resources) > backup_format.MAX_MEMBERS:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单资源数量不合法"
        )
    paths: list[str] = []
    folded_paths: set[str] = set()
    for index, entry in enumerate(resources):
        if not isinstance(entry, dict):
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单资源项不合法"
            )
        listening = "owner_kind" in entry
        if listening:
            entry = _exact_keys(
                entry,
                {
                    "asset_id",
                    "bytes",
                    "derivative_id",
                    "kind",
                    "listening_record_id",
                    "owner_kind",
                    "path",
                    "sha256",
                },
                f"resources[{index}]",
            )
            if entry["owner_kind"] != "listening":
                raise BackupValidationError(
                    "BACKUP_MANIFEST_INVALID", "备份清单资源 owner_kind 不合法"
                )
            listening_record_id = _str(
                entry["listening_record_id"],
                minimum=1,
                maximum=32,
                label="listening_record_id",
            )
            if not _OPAQUE_ID.fullmatch(listening_record_id):
                raise BackupValidationError(
                    "BACKUP_MANIFEST_INVALID",
                    "备份清单资源 listening_record_id 不合法",
                )
        else:
            entry = _exact_keys(
                entry,
                {
                    "asset_id",
                    "bytes",
                    "derivative_id",
                    "kind",
                    "observation_id",
                    "path",
                    "sha256",
                },
                f"resources[{index}]",
            )
            if not _OPAQUE_ID.fullmatch(
                _str(
                    entry["observation_id"],
                    minimum=1,
                    maximum=32,
                    label="observation_id",
                )
            ):
                raise BackupValidationError(
                    "BACKUP_MANIFEST_INVALID",
                    "备份清单资源 observation_id 不合法",
                )
        asset_id = _str(
            entry["asset_id"], minimum=1, maximum=32, label="asset_id"
        )
        if not _OPAQUE_ID.fullmatch(asset_id):
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单资源 asset_id 不合法"
            )
        derivative = entry["derivative_id"]
        if derivative is not None and not _OPAQUE_ID.fullmatch(
            _str(derivative, minimum=1, maximum=32, label="derivative_id")
        ):
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单资源 derivative_id 不合法"
            )
        kind = _str(entry["kind"], minimum=1, maximum=20, label="kind")
        if kind not in ("original", "ai", "export"):
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单资源 kind 不合法"
            )
        path = safe_relative_path(entry["path"])
        if listening:
            if not path.startswith("observations/assets/listening/"):
                raise BackupValidationError(
                    "BACKUP_MANIFEST_INVALID", "备份清单倾听资源路径不合法"
                )
            parts = path.split("/")
            if (
                len(parts) < 6
                or parts[3] != listening_record_id
                or parts[4] != asset_id
            ):
                raise BackupValidationError(
                    "BACKUP_MANIFEST_INVALID", "备份清单倾听资源归属不合法"
                )
            if kind == "original":
                if (
                    derivative is not None
                    or len(parts) != 6
                    or not parts[5].startswith("original.")
                    or "." not in parts[5]
                    or parts[5].split(".", 1)[1]
                    not in ("jpg", "png", "webp", "gif", "bmp")
                ):
                    raise BackupValidationError(
                        "BACKUP_MANIFEST_INVALID",
                        "备份清单倾听原图路径不合法",
                    )
            else:
                if (
                    derivative is None
                    or len(parts) != 7
                    or parts[5] != "derivatives"
                    or parts[6] != f"{derivative}.jpg"
                ):
                    raise BackupValidationError(
                        "BACKUP_MANIFEST_INVALID",
                        "备份清单倾听派生图路径不合法",
                    )
        folded_path = unicodedata.normalize("NFC", path).casefold()
        if folded_path in folded_paths:
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单资源路径大小写或 Unicode 冲突"
            )
        folded_paths.add(folded_path)
        paths.append(path)
        _int(
            entry["bytes"],
            minimum=0,
            maximum=backup_format.MAX_RESOURCE_BYTES,
            label="resources.bytes",
        )
        _hex64(entry["sha256"], "resources.sha256")
    if paths != sorted(paths) or len(set(paths)) != len(paths):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单资源路径未排序或重复"
        )
    counts = _exact_keys(
        manifest["counts"],
        {"database_bytes", "resources", "resources_bytes"},
        "counts",
    )
    _int(
        counts["database_bytes"],
        minimum=0,
        maximum=backup_format.MAX_DATABASE_BYTES,
        label="counts.database_bytes",
    )
    _int(
        counts["resources"],
        minimum=0,
        maximum=backup_format.MAX_MEMBERS,
        label="counts.resources",
    )
    _int(
        counts["resources_bytes"],
        minimum=0,
        maximum=backup_format.MAX_EXPANDED_BYTES,
        label="counts.resources_bytes",
    )
    identity = manifest["source_identity"]
    if not isinstance(identity, dict) or len(identity) > 32:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单 source_identity 不合法"
        )
    for key, value in identity.items():
        _str(key, minimum=1, maximum=64, label="source_identity key")
        if type(value) is bool:
            continue
        if type(value) is int:
            continue
        if not isinstance(value, str) or len(value) > 256:
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单 source_identity 值不合法"
            )
    return manifest


def _validate_image_resource(
    path: Path,
    *,
    resources_root: Path,
    entry: dict[str, Any],
    cancel=None,
) -> None:
    if cancel is not None and cancel.is_set():
        raise BackupValidationError("BACKUP_CANCELLED", "备份已取消")
    try:
        inspection = observation_assets.inspect_managed_asset(
            path, resources_root, max_bytes=backup_format.MAX_RESOURCE_BYTES
        )
    except LocalError as exc:
        raise BackupValidationError(
            "BACKUP_RESOURCE_IMAGE_INVALID", "备份图片无法解码或格式不受支持"
        ) from exc
    if inspection.content_hash != entry["sha256"]:
        raise BackupValidationError(
            "BACKUP_RESOURCE_HASH", "备份图片 hash 与清单不一致"
        )
    if inspection.byte_size != entry["bytes"]:
        raise BackupValidationError(
            "BACKUP_RESOURCE_SIZE", "备份图片大小与清单不一致"
        )
    expected_mime = observation_assets._MIME_BY_FORMAT.get(  # noqa: SLF001
        inspection.image_format
    )
    if expected_mime != entry["mime_type"]:
        raise BackupValidationError(
            "BACKUP_RESOURCE_IMAGE_INVALID", "备份图片格式与登记不一致"
        )
    if entry.get("width") is not None and entry["width"] != inspection.width:
        raise BackupValidationError(
            "BACKUP_RESOURCE_IMAGE_INVALID", "备份图片宽度与登记不一致"
        )
    if entry.get("height") is not None and entry["height"] != inspection.height:
        raise BackupValidationError(
            "BACKUP_RESOURCE_IMAGE_INVALID", "备份图片高度与登记不一致"
        )
    if entry.get("orientation") is not None and entry["orientation"] != inspection.orientation:
        raise BackupValidationError(
            "BACKUP_RESOURCE_IMAGE_INVALID", "备份图片方向与登记不一致"
        )


def validate_manifest(
    manifest: Any,
    *,
    source_db_path: Path,
    resources_root: Path,
    facts: dict[str, Any],
    cancel=None,
) -> dict[str, Any]:
    manifest = _validate_manifest_schema(manifest)
    if manifest["database_revision"] != facts["source_revision"]:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单数据库版本不匹配"
        )
    from app.local import continuity

    try:
        raw_source_declaration = facts.get("source_snapshot_source")
        source_declaration = (
            continuity.SnapshotSourceDeclaration.unbound()
            if raw_source_declaration is None
            else continuity.SnapshotSourceDeclaration.from_dict(
                raw_source_declaration
            )
        )
    except continuity.SnapshotSourceError as exc:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单快照来源声明不合法"
        ) from exc
    if (
        source_declaration.bound
        and source_declaration.snapshot_id != manifest["snapshot_id"]
    ):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单快照来源声明与快照标识不匹配"
        )
    if manifest["ai_contracts"] != facts["source_ai_contracts"]:
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单 AI 契约不匹配"
        )
    database = manifest["database"]
    if (
        database["bytes"] != facts["source_bytes"]
        or database["sha256"] != facts["source_sha256"]
    ):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单数据库 hash 不匹配原始字节"
        )
    db_resources = {
        item["path"]: item for item in iter_registered_resources(source_db_path)
    }
    resources = manifest["resources"]
    if len(resources) != len(db_resources):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单资源数量不匹配"
        )
    seen: set[str] = set()
    total_bytes = 0
    for entry in resources:
        path = entry["path"]
        if path in seen:
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单资源重复"
            )
        seen.add(path)
        db_entry = db_resources.get(path)
        if db_entry is None:
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份清单含未登记资源"
            )
        if entry.get("owner_kind") == "listening":
            if db_entry.get("owner_kind") != "listening":
                raise BackupValidationError(
                    "BACKUP_MANIFEST_INVALID", "备份清单资源身份不匹配"
                )
            for key in (
                "kind",
                "listening_record_id",
                "asset_id",
                "derivative_id",
            ):
                if entry.get(key) != db_entry.get(key):
                    raise BackupValidationError(
                        "BACKUP_MANIFEST_INVALID", "备份清单资源身份不匹配"
                    )
        else:
            if db_entry.get("owner_kind") == "listening":
                raise BackupValidationError(
                    "BACKUP_MANIFEST_INVALID", "备份清单资源身份不匹配"
                )
            for key in (
                "kind",
                "observation_id",
                "asset_id",
                "derivative_id",
            ):
                if entry.get(key) != db_entry.get(key):
                    raise BackupValidationError(
                        "BACKUP_MANIFEST_INVALID", "备份清单资源身份不匹配"
                    )
        target = resources_root.joinpath(*PurePosixPath(path).parts)
        try:
            target.relative_to(resources_root)
        except ValueError:
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份资源路径越界"
            ) from None
        size, digest = _file_hash(
            target,
            limit=backup_format.MAX_RESOURCE_BYTES,
            cancel=cancel,
        )
        if entry["bytes"] != size or entry["sha256"] != digest:
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份资源字节或 hash 不匹配"
            )
        if db_entry["sha256"] != digest:
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份资源与数据库 hash 不匹配"
            )
        if (
            db_entry.get("byte_size") is not None
            and db_entry["byte_size"] != size
        ):
            raise BackupValidationError(
                "BACKUP_MANIFEST_INVALID", "备份资源与数据库大小不匹配"
            )
        image_entry = dict(db_entry)
        image_entry["bytes"] = entry["bytes"]
        image_entry["sha256"] = entry["sha256"]
        _validate_image_resource(
            target,
            resources_root=resources_root,
            entry=image_entry,
            cancel=cancel,
        )
        total_bytes += size
        if total_bytes > backup_format.MAX_EXPANDED_BYTES:
            raise BackupValidationError(
                "BACKUP_SIZE_INVALID", "备份展开体积超过上限"
            )
    if set(seen) != set(db_resources):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单漏登记资源"
        )
    counts = manifest["counts"]
    if (
        counts["resources"] != len(resources)
        or counts["resources_bytes"] != total_bytes
        or counts["database_bytes"] != facts["source_bytes"]
    ):
        raise BackupValidationError(
            "BACKUP_MANIFEST_INVALID", "备份清单计数不匹配"
        )
    return {"resources": len(resources), "resources_bytes": total_bytes}
