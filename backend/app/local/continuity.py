"""Local archive continuity state and transaction-scoped effective changes.

The business database stores only one random archive lineage ``F`` and one
monotonic sequence ``N`` (plus the last effective-change time/module names).
No business content is copied into this state.  Device/target ledgers and K
remain outside the database in the later host batches.

``N`` is advanced exactly once for an outer explicit ``BEGIN IMMEDIATE`` write
transaction only when a business writer records a real effective change.  The
increment is executed in the same SQLite transaction before COMMIT.  Savepoints
are tracked so a rolled-back nested scope discards its own markers while outer
changes still commit once.
"""

from __future__ import annotations

import json
import math
import re
import secrets
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.local.base import utc_now
from app.local.errors import LocalError
from app.local.models import LocalContinuityState

CONTINUITY_TABLE = "local_continuity_state"
SNAPSHOT_SOURCE_TABLE = "local_snapshot_source"
SNAPSHOT_SOURCE_STATES = ("unknown", "root", "parent")
_MODULE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_LINEAGE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6}$")
_EXPECTED_COLUMNS = (
    ("profile_id", "VARCHAR(32)", 1, 1),
    ("lineage_id", "VARCHAR(64)", 1, 0),
    ("change_seq", "INTEGER", 1, 0),
    ("last_change_at", "DATETIME", 0, 0),
    ("changed_modules_json", "JSON", 0, 0),
    ("created_at", "DATETIME", 1, 0),
)
_EXPECTED_XCOLUMNS = (
    (0, "profile_id", "VARCHAR(32)", 1, None, 1, 0),
    (1, "lineage_id", "VARCHAR(64)", 1, None, 0, 0),
    (2, "change_seq", "INTEGER", 1, None, 0, 0),
    (3, "last_change_at", "DATETIME", 0, None, 0, 0),
    (4, "changed_modules_json", "JSON", 0, None, 0, 0),
    (5, "created_at", "DATETIME", 1, None, 0, 0),
)
_EXPECTED_FOREIGN_KEYS = (
    (0, 0, "local_profile", "profile_id", "id", "NO ACTION", "NO ACTION", "NONE"),
)
_EXPECTED_CONTINUITY_DDL = (
    "create table local_continuity_state ( "
    "profile_id varchar(32) not null, "
    "lineage_id varchar(64) not null, "
    "change_seq integer not null, "
    "last_change_at datetime, "
    "changed_modules_json json, "
    "created_at datetime not null, "
    "constraint pk_local_continuity_state primary key (profile_id), "
    "constraint fk_local_continuity_state_profile "
    "foreign key(profile_id) references local_profile (id), "
    "constraint uq_local_continuity_state_lineage unique (lineage_id), "
    "constraint ck_local_continuity_state_lineage "
    "check (length(lineage_id) between 16 and 64), "
    "constraint ck_local_continuity_state_seq "
    "check (typeof(change_seq) = 'integer' and change_seq >= 0) )"
)
_EXPECTED_SNAPSHOT_SOURCE_COLUMNS = (
    ("profile_id", "VARCHAR(32)", 1, 1),
    ("snapshot_id", "VARCHAR(32)", 1, 0),
    ("family_id", "VARCHAR(64)", 1, 0),
    ("change_seq", "INTEGER", 1, 0),
    ("source_state", "VARCHAR(16)", 1, 0),
    ("parent_snapshot_id", "VARCHAR(32)", 0, 0),
    ("parent_package_sha256", "VARCHAR(64)", 0, 0),
    ("created_at", "DATETIME", 1, 0),
)
_EXPECTED_SNAPSHOT_SOURCE_XCOLUMNS = (
    (0, "profile_id", "VARCHAR(32)", 1, None, 1, 0),
    (1, "snapshot_id", "VARCHAR(32)", 1, None, 0, 0),
    (2, "family_id", "VARCHAR(64)", 1, None, 0, 0),
    (3, "change_seq", "INTEGER", 1, None, 0, 0),
    (4, "source_state", "VARCHAR(16)", 1, None, 0, 0),
    (5, "parent_snapshot_id", "VARCHAR(32)", 0, None, 0, 0),
    (6, "parent_package_sha256", "VARCHAR(64)", 0, None, 0, 0),
    (7, "created_at", "DATETIME", 1, None, 0, 0),
)
_EXPECTED_SNAPSHOT_SOURCE_FOREIGN_KEYS = (
    (0, 0, "local_profile", "profile_id", "id", "NO ACTION", "NO ACTION", "NONE"),
)
_EXPECTED_SNAPSHOT_SOURCE_DDL = (
    "create table local_snapshot_source ( "
    "profile_id varchar(32) not null, "
    "snapshot_id varchar(32) not null, "
    "family_id varchar(64) not null, "
    "change_seq integer not null, "
    "source_state varchar(16) not null, "
    "parent_snapshot_id varchar(32), "
    "parent_package_sha256 varchar(64), "
    "created_at datetime not null, "
    "constraint pk_local_snapshot_source primary key (profile_id), "
    "constraint fk_local_snapshot_source_profile "
    "foreign key(profile_id) references local_profile (id), "
    "constraint ck_local_snapshot_source_snapshot "
    "check (length(snapshot_id) = 32), "
    "constraint ck_local_snapshot_source_family "
    "check (length(family_id) between 16 and 64), "
    "constraint ck_local_snapshot_source_seq "
    "check (typeof(change_seq) = 'integer' and change_seq >= 0), "
    "constraint ck_local_snapshot_source_state "
    "check (source_state in ('unknown', 'root', 'parent')), "
    "constraint ck_local_snapshot_source_parent check ("
    "(source_state = 'parent' and parent_snapshot_id is not null "
    "and parent_package_sha256 is not null "
    "and length(parent_snapshot_id) = 32 "
    "and length(parent_package_sha256) = 64) "
    "or (source_state in ('unknown', 'root') "
    "and parent_snapshot_id is null and parent_package_sha256 is null)), "
    "constraint ck_local_snapshot_source_self "
    "check (parent_snapshot_id is null or parent_snapshot_id <> snapshot_id) )"
)

_STATE_KEY = "_wd1_continuity_tx"
_FORCED_KEY = ("__forced__",)
_FORCED_BASELINE = object()
_FORCED_LATEST = object()


@dataclass(frozen=True)
class _ChangeSlot:
    module: str
    baseline: Any
    latest: Any


@dataclass
class _ChangeFrame:
    undo: dict[tuple[str, Any], _ChangeSlot | None] = field(
        default_factory=dict
    )


@dataclass
class _TxState:
    frames: list[_ChangeFrame]
    frame_by_transaction: dict[int, _ChangeFrame] = field(
        default_factory=dict
    )
    outcomes: dict[int, bool] = field(default_factory=dict)
    slots: dict[tuple[str, Any], _ChangeSlot] = field(default_factory=dict)
    applied: bool = False


class ContinuityTransactionRequired(LocalError):
    code = "LOCAL_CONTINUITY_TRANSACTION_REQUIRED"
    status_code = 409
    message = "连续性变更必须在显式写事务中记录"


class ContinuityStateError(LocalError):
    code = "LOCAL_CONTINUITY_STATE_INVALID"
    status_code = 409
    message = "本地档案连续性状态不一致，已暂停写入"


class SnapshotSourceError(LocalError):
    code = "LOCAL_SNAPSHOT_SOURCE_INVALID"
    status_code = 409
    message = "快照来源声明不合法"


@dataclass(frozen=True)
class SnapshotSourceSpec:
    """Caller's claimed source relationship for a newly captured snapshot.

    ``unknown`` preserves missing evidence and is never a confirmed root;
    ``root`` is a teacher-confirmed independent starting point; ``parent``
    names the one direct inherited point with its verified package digest.
    """

    state: str = "unknown"
    parent_snapshot_id: str | None = None
    parent_package_sha256: str | None = None

    def __post_init__(self) -> None:
        if type(self.state) is not str or self.state not in SNAPSHOT_SOURCE_STATES:
            raise SnapshotSourceError("快照来源类型不合法")
        if self.state == "parent":
            if (
                type(self.parent_snapshot_id) is not str
                or not _SNAPSHOT_ID_RE.fullmatch(self.parent_snapshot_id)
                or type(self.parent_package_sha256) is not str
                or not _SHA256_RE.fullmatch(self.parent_package_sha256)
            ):
                raise SnapshotSourceError("快照父点声明不合法")
        elif (
            self.parent_snapshot_id is not None
            or self.parent_package_sha256 is not None
        ):
            raise SnapshotSourceError("无父快照不得携带父点")


@dataclass(frozen=True)
class SnapshotSourceDeclaration:
    """Bound source declaration stored only in an isolated snapshot copy."""

    state: str = "unknown"
    snapshot_id: str | None = None
    family_id: str | None = None
    change_seq: int | None = None
    parent_snapshot_id: str | None = None
    parent_package_sha256: str | None = None

    def __post_init__(self) -> None:
        if type(self.state) is not str or self.state not in SNAPSHOT_SOURCE_STATES:
            raise SnapshotSourceError("快照来源声明类型不合法")
        if self.snapshot_id is None:
            if (
                self.state != "unknown"
                or self.family_id is not None
                or self.change_seq is not None
                or self.parent_snapshot_id is not None
                or self.parent_package_sha256 is not None
            ):
                raise SnapshotSourceError("未绑定快照来源声明不合法")
            return
        if (
            type(self.snapshot_id) is not str
            or not _SNAPSHOT_ID_RE.fullmatch(self.snapshot_id)
        ):
            raise SnapshotSourceError("快照标识不合法")
        if (
            type(self.family_id) is not str
            or not _LINEAGE_RE.fullmatch(self.family_id)
        ):
            raise SnapshotSourceError("快照档案标识不合法")
        if type(self.change_seq) is not int or self.change_seq < 0:
            raise SnapshotSourceError("快照序号不合法")
        if self.state == "parent":
            if (
                type(self.parent_snapshot_id) is not str
                or not _SNAPSHOT_ID_RE.fullmatch(self.parent_snapshot_id)
                or type(self.parent_package_sha256) is not str
                or not _SHA256_RE.fullmatch(self.parent_package_sha256)
                or self.parent_snapshot_id == self.snapshot_id
            ):
                raise SnapshotSourceError("快照父点声明不合法")
        elif (
            self.parent_snapshot_id is not None
            or self.parent_package_sha256 is not None
        ):
            raise SnapshotSourceError("无父快照不得携带父点")

    @property
    def bound(self) -> bool:
        return self.snapshot_id is not None

    @classmethod
    def unbound(cls) -> "SnapshotSourceDeclaration":
        return cls()

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "snapshot_id": self.snapshot_id,
            "family_id": self.family_id,
            "change_seq": self.change_seq,
            "parent_snapshot_id": self.parent_snapshot_id,
            "parent_package_sha256": self.parent_package_sha256,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "SnapshotSourceDeclaration":
        if not isinstance(raw, dict):
            raise SnapshotSourceError("快照来源声明格式不合法")
        required = {
            "state",
            "snapshot_id",
            "family_id",
            "change_seq",
            "parent_snapshot_id",
            "parent_package_sha256",
        }
        if set(raw) != required:
            raise SnapshotSourceError("快照来源声明字段不合法")
        return cls(**raw)


def new_lineage_id() -> str:
    return secrets.token_urlsafe(16)


def table_exists(session: Session) -> bool:
    row = session.connection().exec_driver_sql(
        "SELECT 1 FROM sqlite_master "
        "WHERE type='table' AND name='local_continuity_state'"
    ).first()
    return row is not None


def create_continuity_state(
    session: Session,
    profile_id: str,
    *,
    now: datetime | None = None,
) -> LocalContinuityState:
    timestamp = now or utc_now()
    row = LocalContinuityState(
        profile_id=profile_id,
        lineage_id=new_lineage_id(),
        change_seq=0,
        last_change_at=None,
        changed_modules_json=None,
        created_at=timestamp,
    )
    session.add(row)
    return row


def get_continuity_state(session: Session) -> LocalContinuityState | None:
    rows = list(session.scalars(select(LocalContinuityState)).all())
    if len(rows) > 1:
        raise ContinuityStateError()
    return rows[0] if rows else None


def normalize_effective_value(value: Any) -> Any:
    """Canonical, type-preserving representation for business comparisons."""
    if isinstance(value, Mapping):
        items = [
            (normalize_effective_value(key), normalize_effective_value(item))
            for key, item in value.items()
        ]
        items.sort(key=repr)
        return ("map", tuple(items))
    if isinstance(value, (list, tuple)):
        return ("seq", tuple(normalize_effective_value(item) for item in value))
    if isinstance(value, (set, frozenset)):
        items = [normalize_effective_value(item) for item in value]
        return ("set", tuple(sorted(items, key=repr)))
    if isinstance(value, (datetime, date, time)):
        return ("temporal", type(value).__name__, value.isoformat())
    if isinstance(value, Decimal):
        return ("decimal", str(value))
    if isinstance(value, (bytes, bytearray)):
        return ("bytes", bytes(value).hex())
    if value is None:
        return ("none",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        if math.isnan(value):
            return ("float", "nan")
        if math.isinf(value):
            return ("float", "inf" if value > 0 else "-inf")
        return ("float", 0.0 if value == 0.0 else value)
    if isinstance(value, str):
        return ("str", value)
    return ("other", type(value).__qualname__, repr(value))


def effective_values_equal(left: Any, right: Any) -> bool:
    return normalize_effective_value(left) == normalize_effective_value(right)


def _validate_module(module: object) -> str:
    if not isinstance(module, str) or not _MODULE_RE.fullmatch(module):
        raise ContinuityStateError("连续性变化模块标识不合法")
    return module


def has_explicit_write(session: Session) -> bool:
    state = session.info.get(_STATE_KEY)
    return isinstance(state, _TxState) and bool(state.frames)


def _require_active_state(session: Session) -> _TxState:
    state = session.info.get(_STATE_KEY)
    if not isinstance(state, _TxState) or not state.frames:
        raise ContinuityTransactionRequired()
    rows = session.connection().exec_driver_sql(
        "SELECT profile_id, lineage_id, typeof(change_seq), change_seq, "
        "       last_change_at, changed_modules_json, created_at "
        "FROM local_continuity_state"
    ).fetchall()
    profiles = session.connection().exec_driver_sql(
        "SELECT id FROM local_profile"
    ).fetchall()
    if len(rows) != 1 or len(profiles) != 1:
        raise ContinuityStateError()
    _validate_row_values(rows[0], expected_profile_id=profiles[0][0])
    return state


def _capture_undo(
    state: _TxState,
    slot_key: tuple[str, Any],
    old_slot: _ChangeSlot | None,
) -> None:
    # Every active savepoint (never the outer write frame) must be able to
    # restore the slot state as it was when that savepoint began.
    for frame in state.frames[1:]:
        if slot_key not in frame.undo:
            frame.undo[slot_key] = old_slot


def mark_effective_change(session: Session, module: str) -> None:
    """Mark an already-proven change in the current explicit write transaction.

    Value-based callers should prefer :func:`mark_effective_change_if` with a
    stable ``key`` per record/field so a transaction that returns to its
    original value records zero.
    """
    module = _validate_module(module)
    state = _require_active_state(session)
    slot_key = (module, _FORCED_KEY)
    old_slot = state.slots.get(slot_key)
    if old_slot is not None:
        return
    _capture_undo(state, slot_key, None)
    state.slots[slot_key] = _ChangeSlot(
        module=module,
        baseline=_FORCED_BASELINE,
        latest=_FORCED_LATEST,
    )


def mark_effective_change_if(
    session: Session,
    module: str,
    before: Any,
    after: Any,
    key: Any = None,
) -> bool:
    """Record before/after values for one logical slot in this transaction.

    The outer commit compares the slot's first value with its final value, so
    A→B→A commits net zero for that key.  Distinct records or fields in the
    same module need distinct ``key`` values (for example ``("table", id)``).
    The return value reports whether this particular call observed a change.
    """
    module = _validate_module(module)
    state = _require_active_state(session)
    before_norm = normalize_effective_value(before)
    after_norm = normalize_effective_value(after)
    slot_key = (module, normalize_effective_value(key))
    old_slot = state.slots.get(slot_key)
    _capture_undo(state, slot_key, old_slot)
    if old_slot is None:
        state.slots[slot_key] = _ChangeSlot(
            module=module,
            baseline=before_norm,
            latest=after_norm,
        )
    else:
        state.slots[slot_key] = _ChangeSlot(
            module=module,
            baseline=old_slot.baseline,
            latest=after_norm,
        )
    return before_norm != after_norm


# Older draft/API naming parity for future callers/tests.
record_change = mark_effective_change
record_change_if = mark_effective_change_if


def start_explicit_write(session: Session) -> None:
    if session.info.get(_STATE_KEY) is not None:
        return
    session.info[_STATE_KEY] = _TxState(frames=[_ChangeFrame()])


def cancel_explicit_write(session: Session) -> None:
    session.info.pop(_STATE_KEY, None)


def _select_state_row(connection) -> list[tuple]:
    return connection.exec_driver_sql(
        "SELECT profile_id, lineage_id, typeof(change_seq), change_seq, "
        "       last_change_at, changed_modules_json, created_at "
        "FROM local_continuity_state"
    ).fetchall()


def _apply_change(session: Session, modules: list[str]) -> None:
    connection = session.connection()
    rows = _select_state_row(connection)
    profiles = connection.exec_driver_sql(
        "SELECT id FROM local_profile"
    ).fetchall()
    if not rows and not profiles:
        # An uninitialized empty archive has no F/N identity yet; identity
        # creation itself starts the lineage at N=0 (captured writes before
        # initialization are not teacher-archive changes).
        return
    if len(rows) != 1 or len(profiles) != 1:
        raise ContinuityStateError()
    _validate_row_values(rows[0], expected_profile_id=profiles[0][0])
    profile_id, lineage_id, _seq_type, sequence, _last, _raw, created_at = rows[0]
    stamp = utc_now().strftime("%Y-%m-%d %H:%M:%S.%f")
    modules_json = json.dumps(
        modules, ensure_ascii=False, separators=(",", ":")
    )
    try:
        result = connection.exec_driver_sql(
            "UPDATE local_continuity_state "
            "SET change_seq = change_seq + 1, last_change_at = ?, "
            "    changed_modules_json = ? "
            "WHERE profile_id = ? AND change_seq = ?",
            (stamp, modules_json, profile_id, sequence),
        )
    except Exception as exc:  # noqa: BLE001 - trigger/schema write refusal
        raise ContinuityStateError("连续性计数写入被拒绝") from exc
    if result.rowcount != 1:
        raise ContinuityStateError()
    # A trigger or concurrent/anomalous schema must not let COMMIT succeed
    # with a missing or altered increment.  Verify the exact same row, F and
    # expected N inside this transaction before COMMIT.
    verified = _select_state_row(connection)
    if len(verified) != 1:
        raise ContinuityStateError("连续性状态写入后行数异常")
    (
        after_profile_id,
        after_lineage,
        after_seq_type,
        after_sequence,
        after_last_change,
        after_modules,
        after_created,
    ) = verified[0]
    if (
        after_profile_id != profile_id
        or after_lineage != lineage_id
        or after_seq_type != "integer"
        or type(after_sequence) is not int
        or after_sequence != sequence + 1
        or after_last_change != stamp
        or after_modules != modules_json
        or after_created != created_at
    ):
        raise ContinuityStateError("连续性计数写入未生效或档案身份发生变化")


@event.listens_for(Session, "after_transaction_create")
def _after_transaction_create(session: Session, transaction) -> None:  # noqa: ANN001
    if not getattr(transaction, "nested", False):
        return
    state = session.info.get(_STATE_KEY)
    if not isinstance(state, _TxState):
        return
    frame = _ChangeFrame()
    state.frames.append(frame)
    state.frame_by_transaction[id(transaction)] = frame


@event.listens_for(Session, "before_commit")
def _before_commit(session: Session) -> None:
    if session.in_nested_transaction():
        return
    # SQLAlchemy may dispatch before_commit before its final flush.  Flush any
    # pending ORM assignments so the business capture journal is complete and
    # unmanaged non-explicit writes are rejected before any commit.
    if session.new or session.dirty or session.deleted:
        session.flush()
    state = session.info.get(_STATE_KEY)
    from app.local import business_continuity

    if not isinstance(state, _TxState):
        event_count, _modules, _tables = business_continuity.captured_modules(
            session
        )
        if event_count > 0:
            raise ContinuityTransactionRequired()
        return
    if state.applied:
        return
    if business_continuity.is_suppressed(session):
        # Suppressed paths intentionally add no business count, but capture
        # availability/readability is still verified so a broken journal can
        # never silently commit as zero.
        business_continuity.captured_modules(session)
        state.applied = True
        return
    explicit_modules = {
        slot.module
        for slot in state.slots.values()
        if slot.baseline != slot.latest
    }
    _event_count, captured_modules, _tables = (
        business_continuity.captured_modules(session)
    )
    modules = sorted(explicit_modules | captured_modules)
    if not modules:
        return
    _apply_change(session, modules)
    state.applied = True


@event.listens_for(Session, "after_commit")
def _after_commit(session: Session) -> None:
    state = session.info.get(_STATE_KEY)
    if (
        not isinstance(state, _TxState)
        or not session.in_nested_transaction()
        or len(state.frames) < 2
    ):
        return
    state.outcomes[id(state.frames[-1])] = True


@event.listens_for(Session, "after_rollback")
def _after_rollback(session: Session) -> None:
    state = session.info.get(_STATE_KEY)
    if (
        not isinstance(state, _TxState)
        or not session.in_nested_transaction()
        or len(state.frames) < 2
    ):
        return
    state.outcomes[id(state.frames[-1])] = False


@event.listens_for(Session, "after_transaction_end")
def _after_transaction_end(session: Session, transaction) -> None:  # noqa: ANN001
    state = session.info.get(_STATE_KEY)
    if getattr(transaction, "nested", False):
        if not isinstance(state, _TxState):
            return
        frame = state.frame_by_transaction.pop(id(transaction), None)
        if frame is None:
            return
        outcome = state.outcomes.pop(id(frame), False)
        if not outcome:
            for slot_key, old_slot in frame.undo.items():
                if old_slot is None:
                    state.slots.pop(slot_key, None)
                else:
                    state.slots[slot_key] = old_slot
        for index in range(len(state.frames) - 1, -1, -1):
            if state.frames[index] is frame:
                del state.frames[index]
                break
        return
    if getattr(transaction, "parent", None) is None:
        cancel_explicit_write(session)


def _valid_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not _TIMESTAMP_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        return False
    return True


def _normalized_schema_sql(value: str) -> str:
    from app.local import backup_validate

    return backup_validate._normalize_sql(value)


def _validate_continuity_table(connection: sqlite3.Connection) -> None:
    objects = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE tbl_name=? ORDER BY type, name",
        (CONTINUITY_TABLE,),
    ).fetchall()
    table_rows = [row for row in objects if row[0] == "table"]
    if (
        len(table_rows) != 1
        or table_rows[0][1] != CONTINUITY_TABLE
        or not isinstance(table_rows[0][2], str)
    ):
        raise ContinuityStateError("本地连续性状态表缺失或结构异常")
    for kind, name, sql in objects:
        if kind == "table":
            continue
        if (
            kind == "index"
            and sql is None
            and str(name).startswith(
                f"sqlite_autoindex_{CONTINUITY_TABLE}_"
            )
        ):
            continue
        raise ContinuityStateError("本地连续性状态存在未授权索引或对象")
    try:
        actual_ddl = _normalized_schema_sql(table_rows[0][2])
        expected_ddl = _normalized_schema_sql(_EXPECTED_CONTINUITY_DDL)
    except Exception as exc:  # noqa: BLE001 - untrusted schema text
        raise ContinuityStateError("本地连续性状态DDL无法核对") from exc
    if actual_ddl != expected_ddl:
        raise ContinuityStateError("本地连续性状态DDL与0031可信定义不一致")
    xinfo = connection.execute(
        "PRAGMA table_xinfo(local_continuity_state)"
    ).fetchall()
    if tuple(tuple(row) for row in xinfo) != _EXPECTED_XCOLUMNS:
        raise ContinuityStateError("本地连续性状态列（含隐藏列）异常")
    info = connection.execute(
        "PRAGMA table_info(local_continuity_state)"
    ).fetchall()
    actual_columns = tuple(
        (row[1], row[2], int(row[3]), int(row[5])) for row in info
    )
    if actual_columns != _EXPECTED_COLUMNS:
        raise ContinuityStateError("本地连续性状态表结构异常")
    foreign_keys = connection.execute(
        "PRAGMA foreign_key_list(local_continuity_state)"
    ).fetchall()
    actual_fks = tuple(sorted(tuple(row) for row in foreign_keys))
    if actual_fks != _EXPECTED_FOREIGN_KEYS:
        raise ContinuityStateError("本地连续性状态外键异常")
    index_rows = connection.execute(
        "PRAGMA index_list(local_continuity_state)"
    ).fetchall()
    actual_indexes = []
    for row in index_rows:
        index_name = str(row[1])
        if not index_name.startswith(
            f"sqlite_autoindex_{CONTINUITY_TABLE}_"
        ):
            raise ContinuityStateError("本地连续性状态存在未授权索引")
        quoted_index = '"' + index_name.replace('"', '""') + '"'
        columns = connection.execute(
            f"PRAGMA index_info({quoted_index})"
        ).fetchall()
        actual_indexes.append(
            (
                int(row[2]),
                str(row[3]),
                int(row[4]),
                tuple(column[2] for column in columns),
            )
        )
    expected_indexes = [
        (1, "pk", 0, ("profile_id",)),
        (1, "u", 0, ("lineage_id",)),
    ]
    if sorted(actual_indexes) != sorted(expected_indexes):
        raise ContinuityStateError("本地连续性状态索引约束异常")
    triggers = connection.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger'"
    ).fetchall()
    for _name, tbl_name, trigger_sql in triggers:
        if (
            str(tbl_name).casefold() == CONTINUITY_TABLE
            or CONTINUITY_TABLE in str(trigger_sql or "").casefold()
        ):
            raise ContinuityStateError("本地连续性状态存在未授权触发器")


def _validate_row_values(row: tuple, *, expected_profile_id: object) -> None:
    (
        profile_id,
        lineage_id,
        seq_type,
        change_seq,
        last_change_at,
        modules_raw,
        created_at,
    ) = row
    if not isinstance(profile_id, str) or profile_id != expected_profile_id:
        raise ContinuityStateError("连续性状态与档案不匹配")
    if not isinstance(lineage_id, str) or not _LINEAGE_RE.fullmatch(lineage_id):
        raise ContinuityStateError("连续性谱系标识不合法")
    if (
        seq_type != "integer"
        or type(change_seq) is not int
        or change_seq < 0
    ):
        raise ContinuityStateError("连续性序号不合法")
    if not _valid_timestamp(created_at):
        raise ContinuityStateError("连续性状态创建时间不合法")
    if change_seq == 0:
        if last_change_at is not None or modules_raw is not None:
            raise ContinuityStateError("初始连续性状态包含多余变更记录")
        return
    if not _valid_timestamp(last_change_at):
        raise ContinuityStateError("连续性变更时间不合法")
    if not isinstance(modules_raw, str):
        raise ContinuityStateError("连续性变化模块缺失")
    try:
        modules = json.loads(modules_raw)
    except (TypeError, ValueError) as exc:
        raise ContinuityStateError("连续性变化模块编码不合法") from exc
    if (
        not isinstance(modules, list)
        or not modules
        or len(modules) > 64
        or any(
            not isinstance(item, str) or not _MODULE_RE.fullmatch(item)
            for item in modules
        )
        or len(set(modules)) != len(modules)
        or modules != sorted(modules)
    ):
        raise ContinuityStateError("连续性变化模块列表不合法")


def _validate_snapshot_source_table(connection: sqlite3.Connection) -> None:
    objects = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE tbl_name=? ORDER BY type, name",
        (SNAPSHOT_SOURCE_TABLE,),
    ).fetchall()
    table_rows = [row for row in objects if row[0] == "table"]
    if (
        len(table_rows) != 1
        or table_rows[0][1] != SNAPSHOT_SOURCE_TABLE
        or not isinstance(table_rows[0][2], str)
    ):
        raise ContinuityStateError("快照来源声明表缺失或结构异常")
    for kind, name, sql in objects:
        if kind == "table":
            continue
        if (
            kind == "index"
            and sql is None
            and str(name).startswith(
                f"sqlite_autoindex_{SNAPSHOT_SOURCE_TABLE}_"
            )
        ):
            continue
        raise ContinuityStateError("快照来源声明表存在未授权索引或对象")
    try:
        actual_ddl = _normalized_schema_sql(table_rows[0][2])
        expected_ddl = _normalized_schema_sql(_EXPECTED_SNAPSHOT_SOURCE_DDL)
    except Exception as exc:  # noqa: BLE001 - untrusted schema text
        raise ContinuityStateError("快照来源声明表DDL无法核对") from exc
    if actual_ddl != expected_ddl:
        raise ContinuityStateError("快照来源声明表DDL与0032可信定义不一致")
    xinfo = connection.execute(
        "PRAGMA table_xinfo(local_snapshot_source)"
    ).fetchall()
    if tuple(tuple(row) for row in xinfo) != _EXPECTED_SNAPSHOT_SOURCE_XCOLUMNS:
        raise ContinuityStateError("快照来源声明表列（含隐藏列）异常")
    info = connection.execute(
        "PRAGMA table_info(local_snapshot_source)"
    ).fetchall()
    actual_columns = tuple(
        (row[1], row[2], int(row[3]), int(row[5])) for row in info
    )
    if actual_columns != _EXPECTED_SNAPSHOT_SOURCE_COLUMNS:
        raise ContinuityStateError("快照来源声明表结构异常")
    foreign_keys = connection.execute(
        "PRAGMA foreign_key_list(local_snapshot_source)"
    ).fetchall()
    actual_fks = tuple(sorted(tuple(row) for row in foreign_keys))
    if actual_fks != _EXPECTED_SNAPSHOT_SOURCE_FOREIGN_KEYS:
        raise ContinuityStateError("快照来源声明表外键异常")
    index_rows = connection.execute(
        "PRAGMA index_list(local_snapshot_source)"
    ).fetchall()
    actual_indexes = []
    for row in index_rows:
        index_name = str(row[1])
        if not index_name.startswith(
            f"sqlite_autoindex_{SNAPSHOT_SOURCE_TABLE}_"
        ):
            raise ContinuityStateError("快照来源声明表存在未授权索引")
        quoted_index = '"' + index_name.replace('"', '""') + '"'
        columns = connection.execute(
            f"PRAGMA index_info({quoted_index})"
        ).fetchall()
        actual_indexes.append(
            (
                int(row[2]),
                str(row[3]),
                int(row[4]),
                tuple(column[2] for column in columns),
            )
        )
    expected_indexes = [(1, "pk", 0, ("profile_id",))]
    if sorted(actual_indexes) != sorted(expected_indexes):
        raise ContinuityStateError("快照来源声明表索引约束异常")
    triggers = connection.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger'"
    ).fetchall()
    for _name, tbl_name, trigger_sql in triggers:
        if (
            str(tbl_name).casefold() == SNAPSHOT_SOURCE_TABLE
            or SNAPSHOT_SOURCE_TABLE in str(trigger_sql or "").casefold()
        ):
            raise ContinuityStateError("快照来源声明表存在未授权触发器")


def _validate_snapshot_source_row(
    row: tuple,
    *,
    expected_profile_id: object,
    expected_lineage_id: object,
    expected_change_seq: object,
) -> SnapshotSourceDeclaration:
    (
        profile_id,
        snapshot_id,
        family_id,
        seq_type,
        change_seq,
        source_state,
        parent_snapshot_id,
        parent_package_sha256,
        created_at,
    ) = row
    if not isinstance(profile_id, str) or profile_id != expected_profile_id:
        raise ContinuityStateError("快照来源声明与档案不匹配")
    if not _valid_timestamp(created_at):
        raise ContinuityStateError("快照来源声明时间不合法")
    if (
        seq_type != "integer"
        or type(change_seq) is not int
        or change_seq < 0
        or change_seq != expected_change_seq
        or family_id != expected_lineage_id
    ):
        raise ContinuityStateError("快照来源声明与冻结F/N不一致")
    try:
        declaration = SnapshotSourceDeclaration(
            state=source_state,
            snapshot_id=snapshot_id,
            family_id=family_id,
            change_seq=change_seq,
            parent_snapshot_id=parent_snapshot_id,
            parent_package_sha256=parent_package_sha256,
        )
    except SnapshotSourceError as exc:
        raise ContinuityStateError("快照来源声明字段不合法") from exc
    return declaration


def read_snapshot_source(
    connection: sqlite3.Connection,
    *,
    require_table: bool = False,
) -> SnapshotSourceDeclaration:
    """Read and validate the single snapshot declaration (unbound if absent)."""
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if SNAPSHOT_SOURCE_TABLE not in tables:
        if require_table:
            raise ContinuityStateError("快照来源声明表缺失")
        return SnapshotSourceDeclaration.unbound()
    _validate_snapshot_source_table(connection)
    profiles = connection.execute("SELECT id FROM local_profile").fetchall()
    rows = connection.execute(
        "SELECT profile_id, snapshot_id, family_id, typeof(change_seq), "
        "       change_seq, source_state, parent_snapshot_id, "
        "       parent_package_sha256, created_at "
        "FROM local_snapshot_source"
    ).fetchall()
    if not profiles:
        if rows:
            raise ContinuityStateError("无档案却存在快照来源声明")
        return SnapshotSourceDeclaration.unbound()
    states = connection.execute(
        "SELECT profile_id, lineage_id, change_seq "
        "FROM local_continuity_state"
    ).fetchall()
    if len(profiles) != 1 or len(states) != 1:
        raise ContinuityStateError("快照来源声明缺少唯一档案连续性状态")
    if len(rows) > 1:
        raise ContinuityStateError("快照来源声明重复")
    if not rows:
        return SnapshotSourceDeclaration.unbound()
    state_row = states[0]
    return _validate_snapshot_source_row(
        rows[0],
        expected_profile_id=state_row[0],
        expected_lineage_id=state_row[1],
        expected_change_seq=state_row[2],
    )


def _connect_for_snapshot_mutation(path: str | Path) -> sqlite3.Connection:
    target = Path(path)
    if not target.is_file():
        raise SnapshotSourceError("快照隔离副本不存在")
    connection = sqlite3.connect(str(target))
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def bind_snapshot_source_database(
    db_path: str | Path,
    *,
    snapshot_id: str,
    spec: SnapshotSourceSpec | None = None,
) -> SnapshotSourceDeclaration:
    """Bind a new snapshot's direct source into its isolated database copy.

    The active database is never passed here.  F and N are read from the
    frozen copy and must match the new declaration; no row in
    ``local_continuity_state`` is touched and N never advances.
    """
    if type(snapshot_id) is not str or not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise SnapshotSourceError("快照标识不合法")
    if spec is None:
        spec = SnapshotSourceSpec()
    if not isinstance(spec, SnapshotSourceSpec):
        raise SnapshotSourceError("快照来源类型不合法")
    if spec.state == "parent" and spec.parent_snapshot_id == snapshot_id:
        raise SnapshotSourceError("快照不得以自身为父点")
    connection = _connect_for_snapshot_mutation(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if (
            CONTINUITY_TABLE not in tables
            or SNAPSHOT_SOURCE_TABLE not in tables
        ):
            raise SnapshotSourceError("隔离副本缺少连续性技术表")
        profiles = connection.execute(
            "SELECT id FROM local_profile"
        ).fetchall()
        states = connection.execute(
            "SELECT profile_id, lineage_id, change_seq "
            "FROM local_continuity_state"
        ).fetchall()
        existing = connection.execute(
            "SELECT COUNT(*) FROM local_snapshot_source"
        ).fetchone()[0]
        if not profiles:
            if states or existing:
                raise ContinuityStateError("无档案却存在快照来源状态")
            return SnapshotSourceDeclaration.unbound()
        if (
            len(profiles) != 1
            or len(states) != 1
            or states[0][0] != profiles[0][0]
        ):
            raise ContinuityStateError("档案连续性状态缺失或重复")
        if existing:
            raise ContinuityStateError("隔离副本已包含快照来源声明")
        declaration = SnapshotSourceDeclaration(
            state=spec.state,
            snapshot_id=snapshot_id,
            family_id=states[0][1],
            change_seq=states[0][2],
            parent_snapshot_id=spec.parent_snapshot_id,
            parent_package_sha256=spec.parent_package_sha256,
        )
        timestamp = datetime.now(timezone.utc).replace(tzinfo=None).strftime(
            "%Y-%m-%d %H:%M:%S.%f"
        )
        connection.execute(
            "INSERT INTO local_snapshot_source "
            "(profile_id, snapshot_id, family_id, change_seq, source_state, "
            " parent_snapshot_id, parent_package_sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                profiles[0][0],
                declaration.snapshot_id,
                declaration.family_id,
                declaration.change_seq,
                declaration.state,
                declaration.parent_snapshot_id,
                declaration.parent_package_sha256,
                timestamp,
            ),
        )
        connection.commit()
        return declaration
    except SnapshotSourceError:
        connection.rollback()
        raise
    except ContinuityStateError:
        connection.rollback()
        raise
    except sqlite3.Error as exc:
        connection.rollback()
        raise SnapshotSourceError("快照来源声明无法写入隔离副本") from exc
    finally:
        connection.close()


def clear_snapshot_source_database(db_path: str | Path) -> int:
    """Clear any snapshot-specific declaration from a copy before active use."""
    target = Path(db_path)
    if not target.is_file():
        raise ContinuityStateError("待清理数据库不存在")
    connection = sqlite3.connect(str(target))
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if SNAPSHOT_SOURCE_TABLE not in tables:
            return 0
        result = connection.execute(
            "DELETE FROM local_snapshot_source"
        )
        connection.commit()
        return int(result.rowcount or 0)
    except sqlite3.Error as exc:
        connection.rollback()
        raise ContinuityStateError("快照来源声明无法清理") from exc
    finally:
        connection.close()


def validate_continuity_connection(
    connection: sqlite3.Connection,
    *,
    require_table: bool = True,
    require_no_snapshot_declaration: bool = False,
) -> bool:
    """Strictly validate continuity and any snapshot-source declaration."""
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if CONTINUITY_TABLE not in tables:
        if require_table or SNAPSHOT_SOURCE_TABLE in tables:
            raise ContinuityStateError("本地连续性状态表缺失")
        return False
    _validate_continuity_table(connection)
    if SNAPSHOT_SOURCE_TABLE in tables:
        _validate_snapshot_source_table(connection)
    elif require_table or require_no_snapshot_declaration:
        raise ContinuityStateError("快照来源声明表缺失")
    profiles = connection.execute(
        "SELECT id FROM local_profile"
    ).fetchall()
    states = connection.execute(
        "SELECT profile_id FROM local_continuity_state"
    ).fetchall()
    source_rows = (
        connection.execute(
            "SELECT profile_id, snapshot_id, family_id, typeof(change_seq), "
            "       change_seq, source_state, parent_snapshot_id, "
            "       parent_package_sha256, created_at "
            "FROM local_snapshot_source"
        ).fetchall()
        if SNAPSHOT_SOURCE_TABLE in tables
        else []
    )
    if require_no_snapshot_declaration and source_rows:
        raise ContinuityStateError("活动档案不得携带快照来源声明")
    if not profiles:
        if states:
            raise ContinuityStateError("无档案却存在连续性状态")
        if source_rows:
            raise ContinuityStateError("无档案却存在快照来源声明")
        return True
    if len(profiles) != 1 or len(states) != 1:
        raise ContinuityStateError("本地档案连续性状态缺失或重复")
    if len(source_rows) > 1:
        raise ContinuityStateError("本地档案快照来源声明重复")
    row = connection.execute(
        "SELECT profile_id, lineage_id, typeof(change_seq), change_seq, "
        "       last_change_at, changed_modules_json, created_at "
        "FROM local_continuity_state"
    ).fetchone()
    if row is None:
        raise ContinuityStateError("本地档案连续性状态缺失")
    _validate_row_values(row, expected_profile_id=profiles[0][0])
    if source_rows:
        _validate_snapshot_source_row(
            source_rows[0],
            expected_profile_id=row[0],
            expected_lineage_id=row[1],
            expected_change_seq=row[3],
        )
    return True


def validate_database_state(db_path: str | Path) -> None:
    path = Path(db_path)
    uri = f"{path.as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        validate_continuity_connection(
            connection,
            require_table=True,
            require_no_snapshot_declaration=True,
        )
    finally:
        connection.close()


__all__ = [
    "CONTINUITY_TABLE",
    "SNAPSHOT_SOURCE_TABLE",
    "SNAPSHOT_SOURCE_STATES",
    "ContinuityStateError",
    "ContinuityTransactionRequired",
    "SnapshotSourceDeclaration",
    "SnapshotSourceError",
    "SnapshotSourceSpec",
    "bind_snapshot_source_database",
    "clear_snapshot_source_database",
    "create_continuity_state",
    "effective_values_equal",
    "get_continuity_state",
    "has_explicit_write",
    "mark_effective_change",
    "mark_effective_change_if",
    "new_lineage_id",
    "normalize_effective_value",
    "read_snapshot_source",
    "record_change",
    "record_change_if",
    "table_exists",
    "validate_continuity_connection",
    "validate_database_state",
]
