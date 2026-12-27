"""Isolated P3.1 drill entry for the collaboration schema slice.

Three pure functions, no CLI, no public route, no implicit migration.  They
reuse the frozen ``schema.py`` helpers so drill classification, orphan
detection and the header DDL stay byte-identical with the production path.
Legacy 0014 data is read-only here: nothing in this module writes to,
deletes or renames a 0014 table.  The frozen SQL files are re-read from
disk and their SHA-256 must still match the static manifest before any
drill step runs.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any

from .schema import (
    HEADER_DDL,
    HEADER_TABLE,
    CURRENT_0015_RECEIPT_TABLE,
    LEGACY_0014_RECEIPT_TABLE,
    _find_orphans,
    _load_manifest,
    _read_snapshot,
    classify_collaboration_schema,
    validate_private_root,
)
from .security import digest_bearer_token


_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_REGISTER_LOCK = "kgm_collab_register_0015"
_REGISTER_LOCK_TIMEOUT = 10
_REGISTER_LOCK_RESULT = 1
_SEED_TABLE = "prompt_release_state"
_SEED_COLUMNS = ("id", "last_sequence")
_SEED_VALUE = (1, 0)
_LEGACY_STATES = ("headless_0014", "legacy_0014")
_HEADER_STATES = ("headless_0015", "current_0015")
_REQUIRED_RECEIPT_FIELDS = (
    "teacher_id",
    "request_id",
    "request_fingerprint",
    "verify_hash",
)
_MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[2] / "migrations_collaboration" / "mysql"
)
_EXPECTED_TABLES = 25
_MISSING = object()
_RETAINED_KEY_VERSION = "v14-synthetic-1"
_RETAINED_IDENTITY_BASIS = "verified-original-teacher"


class DrillError(RuntimeError):
    """Raised when a drill step is refused on the live state."""


def _canonical_request_id(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, AttributeError, TypeError):
        return False
def _validated_legacy_row(row: Any) -> tuple[str, str, str, str]:
    """Validate one input row; raise DrillError on any defect."""

    if not isinstance(row, dict):
        raise DrillError("legacy receipt row must be a dict")
    extra = set(row) - set(_REQUIRED_RECEIPT_FIELDS)
    if extra:
        raise DrillError(f"legacy receipt row has unexpected fields: {sorted(extra)}")
    for field in _REQUIRED_RECEIPT_FIELDS:
        if field not in row:
            raise DrillError(f"legacy receipt row missing {field}")
        if not isinstance(row[field], str):
            raise DrillError(f"legacy receipt {field} must be a string")
    if not _HEX32.fullmatch(row["teacher_id"]):
        raise DrillError("legacy receipt teacher_id must be 32 lowercase hex")
    if not _canonical_request_id(row["request_id"]):
        raise DrillError(
            "legacy receipt request_id must be a canonical UUID string"
        )
    for field in ("request_fingerprint", "verify_hash"):
        if not _HEX64.fullmatch(row[field]):
            raise DrillError(f"legacy receipt {field} must be 64 lowercase hex")
    return (
        row["teacher_id"],
        row["request_id"],
        row["request_fingerprint"],
        row["verify_hash"],
    )
def _parsed_result(value: Any) -> Any:
    """Parse a stored result_json column.

    MySQL JSON columns commonly arrive as str, so json.loads runs before
    the dict check.  The legacy table declares result_json NOT NULL,
    so only a valid dict counts: the parsed dict, or _MISSING for a
    NULL, malformed JSON or non-dict payload; that row never matches.
    """

    if value is None:
        return _MISSING
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return _MISSING
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return _MISSING
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return _MISSING
        if isinstance(parsed, dict):
            return parsed
    return _MISSING
def _verify_frozen_sql() -> None:
    """Real migration file bytes must still match the frozen manifest."""

    manifest = _load_manifest()
    for version in (14, 15):
        expected = manifest["versions"][str(version)]
        matches = sorted(_MIGRATIONS_DIR.glob(f"{version:04d}*.sql"))
        if len(matches) != 1:
            raise DrillError(
                f"version {version} has {len(matches)} frozen sql files in "
                f"{_MIGRATIONS_DIR}, expected exactly 1"
            )
        path = matches[0]
        if path.stem != expected["name"]:
            raise DrillError(
                f"frozen sql {path.name} stem does not match manifest name "
                f"{expected['name']}"
            )
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected["checksum"]:
            raise DrillError(
                f"frozen sql {path.name} sha256 drift: got {actual}, "
                f"manifest {expected['checksum']}"
            )


def verify_legacy_receipts(engine: Any, rows: list[dict]) -> dict:
    """Read-only verification of legacy 0014 receipt rows.

    The live database must classify as headless_0014 or legacy_0014 and
    hold no orphan rows.  Each input row carries exactly the four
    identifying fields and matches a stored row only when all four are
    byte-equal; a row that fails validation yields None at its position
    without raising for the batch.  A stored row without a valid dict
    result is excluded from matching.  Proof digests never appear in
    the output.
    Internal reconciliation only: this digest-equality lookup is
    not a caller-facing recovery entry and must not infer real
    proof sources.  Use verify_raw_receipts for the raw-token path.
    """

    _verify_frozen_sql()
    with engine.connect() as conn:
        snapshot = _read_snapshot(conn)
        state = classify_collaboration_schema(snapshot)
        if state.name not in _LEGACY_STATES:
            raise DrillError(
                f"legacy receipt drill requires headless_0014 or legacy_0014, "
                f"got {state.name}"
            )
        orphans = _find_orphans(conn, 14)
        if orphans:
            raise DrillError(f"legacy 0014 orphans present: {orphans[:3]}")
        stored = conn.exec_driver_sql(
            f"SELECT teacher_id, request_id, request_fingerprint, verify_hash, "
            f"result_json FROM `{LEGACY_0014_RECEIPT_TABLE}`"
        ).all()
    index: dict[tuple[str, str, str, str], Any] = {}
    for teacher_id, request_id, fingerprint, verify_hash, result_json in stored:
        parsed = _parsed_result(result_json)
        if parsed is _MISSING:
            continue
        index[(teacher_id, request_id, fingerprint, verify_hash)] = parsed
    matched = 0
    results: list[Any] = []
    for row in rows:
        try:
            key = _validated_legacy_row(row)
        except DrillError:
            results.append(None)
            continue
        stored_result = index.get(key, _MISSING)
        if stored_result is _MISSING:
            results.append(None)
            continue
        matched += 1
        results.append(stored_result)
    return {"matched": matched, "results": results}


def _business_state(conn: Any, version: int) -> dict[str, Any]:
    """Structure plus rows of every whitelisted business table."""

    manifest = _load_manifest()
    whitelist = set(manifest["versions"][str(version)]["tables"])
    state: dict[str, Any] = {}
    for (table,) in conn.exec_driver_sql("SHOW TABLES").all():
        if table == HEADER_TABLE:
            continue
        if table not in whitelist:
            raise DrillError(
                f"business table {table!r} is not in the frozen manifest whitelist"
            )
        create_sql = conn.exec_driver_sql(f"SHOW CREATE TABLE `{table}`").one()[1]
        rows = [
            tuple(row)
            for row in conn.exec_driver_sql(f"SELECT * FROM `{table}`").all()
        ]
        state[table] = (create_sql, sorted(rows, key=repr))
    return state


def _rows_backup_digest(conn: Any, version: int) -> str:
    """Stable SHA-256 over every business table structure and rows."""

    state = _business_state(conn, version)
    return hashlib.sha256(repr(sorted(state.items())).encode("utf-8")).hexdigest()


def _verify_seed_baseline(conn: Any, context: str) -> None:
    """Exactly one prompt_release_state row holding (1, 0)."""

    seed = conn.exec_driver_sql(
        f"SELECT {', '.join(_SEED_COLUMNS)} FROM `{_SEED_TABLE}` "
        f"ORDER BY `{_SEED_COLUMNS[0]}` LIMIT 2"
    ).all()
    if len(seed) != 1 or tuple(seed[0]) != _SEED_VALUE:
        raise DrillError(
            f"{context} requires exactly one (1, 0) prompt_release_state row"
        )


def prepare_headless_0015(engine: Any) -> dict:
    """Independent verification of a headless 0015 database.

    Returns ok True with version 15 tables 25 and rows_backup sha256 when
    the database is a complete headless 0015 with no orphans and exactly
    one valid 0005 seed row.  Business rows may exist alongside the seed.
    Refusal returns ok False; a hard failure raises.
    """

    try:
        _verify_frozen_sql()
        with engine.connect() as conn:
            snapshot = _read_snapshot(conn)
            state = classify_collaboration_schema(snapshot)
            if state.name != "headless_0015":
                return {"ok": False}
            business = [t for t in snapshot["tables"] if t != HEADER_TABLE]
            if len(business) != _EXPECTED_TABLES:
                return {"ok": False}
            if _find_orphans(conn, 15):
                return {"ok": False}
            _verify_seed_baseline(conn, "prepare_headless_0015")
            digest = _rows_backup_digest(conn, 15)
    except DrillError:
        raise
    except Exception:
        return {"ok": False}
    return {"ok": True, "version": 15, "tables": 25, "rows_backup": digest}


def register_0015(
    engine: Any,
    *,
    private_root: Path,
    expected_db: str,
    backup_sha256: str,
) -> dict:
    """Explicit registration of a headless 0015 database.

    The caller independently rebuilds a backup first and passes the
    rebuilt backup rows_backup digest.  Inside a GET_LOCK mutex the real
    database name, private root, original SQL digest, static structure,
    orphans and backup digest are re-verified; only then may a headless
    0015 gain the header table and exactly one version row.  An already
    registered current_0015 is idempotent under the same full precondition
    set; every other state is refused without writing.
    """

    validate_private_root(str(private_root))
    with engine.connect() as conn:
        try:
            acquired = conn.exec_driver_sql(
                f"SELECT GET_LOCK({_REGISTER_LOCK!r}, {_REGISTER_LOCK_TIMEOUT})"
            ).scalar()
            if acquired != _REGISTER_LOCK_RESULT:
                raise DrillError(
                    "register_0015 could not acquire the registration lock"
                )
            result = _register_locked(conn, expected_db, backup_sha256)
            released = conn.exec_driver_sql(
                f"SELECT RELEASE_LOCK({_REGISTER_LOCK!r})"
            ).scalar()
            if released != _REGISTER_LOCK_RESULT:
                raise DrillError(
                    "register_0015 could not release the registration lock"
                )
            return result
        except BaseException:
            conn.invalidate()
            raise


def _register_locked(conn: Any, expected_db: str, backup_sha256: str) -> dict:
    real_db = conn.exec_driver_sql("SELECT DATABASE()").scalar()
    if real_db != expected_db:
        raise DrillError(
            f"register_0015 expected database {expected_db!r}, "
            f"connected to {real_db!r}"
        )
    if not isinstance(backup_sha256, str) or not _HEX64.fullmatch(backup_sha256):
        raise DrillError("register_0015 backup digest must be 64 lowercase hex")
    _verify_frozen_sql()
    digest = _rows_backup_digest(conn, 15)
    if digest != backup_sha256:
        raise DrillError("register_0015 backup digest mismatch")
    snapshot = _read_snapshot(conn)
    state = classify_collaboration_schema(snapshot)
    if state.name not in _HEADER_STATES:
        raise DrillError(f"register_0015 refuses state {state.name}")
    business = [t for t in snapshot["tables"] if t != HEADER_TABLE]
    if len(business) != _EXPECTED_TABLES:
        raise DrillError(
            f"register_0015 requires {_EXPECTED_TABLES} business tables, "
            f"got {len(business)}"
        )
    if _find_orphans(conn, 15):
        raise DrillError("register_0015 refuses orphans")
    _verify_seed_baseline(conn, "register_0015")
    if state.name == "current_0015":
        conn.rollback()
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        _lock_business_tables(conn, 15)
        conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}` FOR UPDATE")
        again = classify_collaboration_schema(_read_snapshot(conn))
        if again.name != "current_0015":
            raise DrillError(f"register_0015 drift under lock: {again.name}")
        _verify_seed_baseline(conn, "register_0015")
        if _find_orphans(conn, 15):
            raise DrillError("register_0015 drift under lock: orphans")
        if _rows_backup_digest(conn, 15) != backup_sha256:
            raise DrillError("register_0015 drift under lock: data digest")
        return {"ok": True, "created": False}
    version = _load_manifest()["versions"]["15"]
    conn.exec_driver_sql(HEADER_DDL)
    conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    _lock_business_tables(conn, 15)
    conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}` FOR UPDATE")
    guard = classify_collaboration_schema(_read_snapshot(conn))
    if not (
        guard.name == "invalid_header"
        and guard.version == 15
        and guard.detail == {"rows": 0}
    ):
        raise DrillError(f"register_0015 drift under lock: {guard.name}")
    _verify_seed_baseline(conn, "register_0015")
    if _find_orphans(conn, 15):
        raise DrillError("register_0015 drift under lock: orphans")
    if _rows_backup_digest(conn, 15) != backup_sha256:
        raise DrillError("register_0015 drift under lock: data digest")
    conn.exec_driver_sql(
        f"INSERT INTO `{HEADER_TABLE}` (version, name, checksum, db_name) "
        f"VALUES (15, %s, %s, %s)",
        (version["name"], version["checksum"], real_db),
    )
    conn.commit()
    fresh_state = classify_collaboration_schema(_read_snapshot(conn))
    if fresh_state.name != "current_0015":
        raise DrillError(
            f"register_0015 reopen classification is {fresh_state.name}, "
            f"not current_0015"
        )
    return {"ok": True, "created": True}

_COUNT_FIELDS = (
    "revoked_tokens",
    "removed_memberships",
    "removed_game_configs",
    "detached_library_activities",
    "detached_weekly_confirmations",
)


def _valid_result(result: Any) -> dict[str, int] | None:
    """Non-empty subset of the five count fields; non-negative ints, no bool."""

    if not isinstance(result, dict) or not result:
        return None
    for key, value in result.items():
        if key not in _COUNT_FIELDS:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
    return dict(result)

def _raw_row_key(row: Any, teacher_id: str, pepper: str) -> Any:
    """Validate one raw-token row; None on any defect."""

    if not isinstance(row, dict):
        return None
    if set(row) != {"teacher_id", "request_id", "request_fingerprint", "verify_token"}:
        return None
    for field in ("teacher_id", "request_id", "request_fingerprint", "verify_token"):
        value = row[field]
        if not isinstance(value, str) or not value:
            return None
    if row["teacher_id"] != teacher_id:
        return None
    if not _canonical_request_id(row["request_id"]):
        return None
    if not _HEX64.fullmatch(row["request_fingerprint"]):
        return None
    digest = digest_bearer_token(row["verify_token"], pepper)
    return (row["teacher_id"], row["request_id"], row["request_fingerprint"], digest)

def verify_raw_receipts(
    engine: Any,
    rows: list[dict],
    *,
    teacher_id: str,
    pepper: str,
    reverified: bool,
) -> dict:
    """Offline drill lookup by the raw single-purpose token.

    Drill-only.  The trusted caller re-verifies the synthetic context and
    passes the literal ``reverified=True``, the canonical 32-hex teacher
    and a non-empty independent synthetic pepper; any other context
    refuses the whole batch before the database is touched.  Each row
    carries the raw token, never a digest: the digest is computed here
    with ``security.digest_bearer_token`` and compared against the stored
    verify_hash, so a stored digest replayed as a token never matches.
    Missing, cross-teacher, wrong-proof, mixed and extra-field rows yield
    None at their position.  Results are limited to a non-empty subset of
    the five count fields with non-negative integers; bool is rejected.
    This drill proves synthetic lookups only and must not be used to
    infer real historical proof sources.
    """

    if reverified is not True:
        raise DrillError("verify_raw_receipts requires the literal reverified=True")
    if not isinstance(teacher_id, str) or not _HEX32.fullmatch(teacher_id):
        raise DrillError("verify_raw_receipts requires a canonical 32-hex teacher")
    if not isinstance(pepper, str) or not pepper:
        raise DrillError("verify_raw_receipts requires a non-empty synthetic pepper")
    _verify_frozen_sql()
    with engine.connect() as conn:
        snapshot = _read_snapshot(conn)
        state = classify_collaboration_schema(snapshot)
        if state.name not in _LEGACY_STATES:
            raise DrillError(
                f"raw receipt drill requires headless_0014 or legacy_0014, "
                f"got {state.name}"
            )
        orphans = _find_orphans(conn, 14)
        if orphans:
            raise DrillError(f"legacy 0014 orphans present: {orphans[:3]}")
        stored = conn.exec_driver_sql(
            f"SELECT teacher_id, request_id, request_fingerprint, verify_hash, "
            f"result_json FROM `{LEGACY_0014_RECEIPT_TABLE}`"
        ).all()
    index: dict[tuple[str, str, str], Any] = {}
    for t_id, r_id, fingerprint, verify_hash, result_json in stored:
        parsed = _parsed_result(result_json)
        if parsed is _MISSING:
            continue
        valid = _valid_result(parsed)
        if valid is None:
            continue
        index[(t_id, r_id, fingerprint)] = (verify_hash, valid)
    matched = 0
    results: list[Any] = []
    for row in rows:
        key = _raw_row_key(row, teacher_id, pepper)
        if key is None:
            results.append(None)
            continue
        entry = index.get(key[:3], _MISSING)
        if entry is _MISSING or entry[0] != key[3]:
            results.append(None)
            continue
        matched += 1
        results.append(entry[1])
    return {"matched": matched, "results": results}

def _lock_business_tables(conn: Any, version: int) -> list[str]:
    """FOR UPDATE every manifest table in fixed order, empty ones included.

    Runs inside the caller's REPEATABLE READ transaction so the guard
    rechecks share one locked view until the version row commits.
    """

    manifest = _load_manifest()
    order = sorted(manifest["versions"][str(version)]["tables"])
    for table in order:
        conn.exec_driver_sql(f"SELECT * FROM `{table}` FOR UPDATE")
    return order

def _legacy_row_count(conn: Any, context: str) -> int:
    """COUNT(*) of the legacy receipts table; unclear reads are refused."""

    try:
        count = conn.exec_driver_sql(
            f"SELECT COUNT(*) FROM `{LEGACY_0014_RECEIPT_TABLE}`"
        ).scalar()
    except Exception:
        raise DrillError(f"{context} could not count legacy receipts") from None
    if (
        count is None
        or isinstance(count, bool)
        or not isinstance(count, int)
        or count < 0
    ):
        raise DrillError(f"{context} could not count legacy receipts")
    return int(count)

def census_0014(engine: Any) -> dict:
    """Read-only legacy 0014 triage for plan B.

    Only a compliant 0014, with or without its old header, is counted:
    frozen SQL bytes, full v14 structure and zero orphans.  A missing or
    unreadable receipts table is refused and never reported as zero
    rows.  The result carries the row count only, never identities.
    """

    _verify_frozen_sql()
    with engine.connect() as conn:
        state = classify_collaboration_schema(_read_snapshot(conn))
        if state.name not in _LEGACY_STATES:
            raise DrillError(
                f"census_0014 requires headless_0014 or legacy_0014, "
                f"got {state.name}"
            )
        if _find_orphans(conn, 14):
            raise DrillError("census_0014 refuses orphans")
        rows = _legacy_row_count(conn, "census_0014")
    return {"ok": True, "legacy_rows": rows}

def _reconcile_side(conn: Any, side: str, version: int) -> None:
    """Classify, orphan-check and seed-check one reconciled side."""

    legal = _LEGACY_STATES if version == 14 else _HEADER_STATES
    state = classify_collaboration_schema(_read_snapshot(conn))
    if state.name not in legal:
        raise DrillError(
            f"reconcile_rebuild {side} requires one of {', '.join(legal)}, "
            f"got {state.name}"
        )
    if _find_orphans(conn, version):
        raise DrillError(f"reconcile_rebuild {side} refuses orphans")
    _verify_seed_baseline(conn, f"reconcile_rebuild {side}")

def _reconcile_business(source: Any, target: Any, version: int) -> str:
    """Compare business structure and rows table by table; return digest."""

    source_state = _business_state(source, version)
    target_state = _business_state(target, version)
    if set(source_state) != set(target_state):
        raise DrillError(
            "reconcile_rebuild business table sets differ: "
            f"{sorted(set(source_state) ^ set(target_state))[:5]}"
        )
    for table in source_state:
        if source_state[table] != target_state[table]:
            raise DrillError(f"reconcile_rebuild differs on table {table!r}")
    return _rows_backup_digest(source, version)

def reconcile_rebuild(
    source_engine: Any,
    target_engine: Any,
    *,
    version: int,
) -> dict:
    """Read-only comparison of a restored target against its source.

    Only versions 14 and 15.  Both sides must classify into the same
    version family with zero orphans and the 0005 seed, under different
    database identities.  Business structure and rows are compared table
    by table; the digest excludes the header.  The caller must guarantee
    externally isolated write-stop: this drill keeps no ongoing write
    protection and performs no writes.
    """

    if version not in (14, 15):
        raise DrillError("reconcile_rebuild only supports versions 14 and 15")
    _verify_frozen_sql()
    with source_engine.connect() as source, target_engine.connect() as target:
        source_db = source.exec_driver_sql("SELECT DATABASE()").scalar()
        target_db = target.exec_driver_sql("SELECT DATABASE()").scalar()
        if not source_db or not target_db:
            raise DrillError("reconcile_rebuild requires two selected databases")
        if source_db == target_db:
            raise DrillError("reconcile_rebuild requires two different databases")
        _reconcile_side(source, "source", version)
        _reconcile_side(target, "target", version)
        digest = _reconcile_business(source, target, version)
        result: dict[str, Any] = {
            "ok": True,
            "digest": digest,
            "version": version,
            "legacy_rows": None,
        }
        if version == 14:
            count = _legacy_row_count(source, "reconcile_rebuild")
            result["legacy_rows"] = count
            result["route"] = "normal" if count == 0 else "readonly"
    return result

def _fresh_side_gate(conn: Any, side: str, version: int) -> None:
    """Compliance gate for one new_request_id_is_fresh side."""

    legal = _LEGACY_STATES if version == 14 else _HEADER_STATES
    state = classify_collaboration_schema(_read_snapshot(conn))
    if state.name not in legal:
        raise DrillError(
            f"new_request_id_is_fresh {side} requires a compliant "
            f"{version:04d} database, got {state.name}"
        )
    if _find_orphans(conn, version):
        raise DrillError(f"new_request_id_is_fresh {side} refuses orphans")

def new_request_id_is_fresh(
    legacy_engine: Any,
    current_engine: Any,
    request_id: str,
) -> bool:
    """True only when a canonical UUID is absent from both receipt tables.

    The legacy side must be a compliant 0014 family database and the
    current side a compliant 0015 family database, holding different
    database identities.  Strictly read-only: no id is ever written and
    a collision only returns False.
    """

    if not _canonical_request_id(request_id):
        raise DrillError("new_request_id_is_fresh requires a canonical UUID string")
    _verify_frozen_sql()
    with legacy_engine.connect() as legacy, current_engine.connect() as current:
        legacy_db = legacy.exec_driver_sql("SELECT DATABASE()").scalar()
        current_db = current.exec_driver_sql("SELECT DATABASE()").scalar()
        if not legacy_db or not current_db:
            raise DrillError("new_request_id_is_fresh requires two selected databases")
        if legacy_db == current_db:
            raise DrillError("new_request_id_is_fresh requires two different databases")
        _fresh_side_gate(legacy, "legacy", 14)
        _fresh_side_gate(current, "current", 15)
        for side, conn, table in (
            ("legacy", legacy, LEGACY_0014_RECEIPT_TABLE),
            ("current", current, CURRENT_0015_RECEIPT_TABLE),
        ):
            try:
                hit = conn.exec_driver_sql(
                    f"SELECT 1 FROM `{table}` WHERE request_id = %s LIMIT 1",
                    (request_id,),
                ).first()
            except Exception:
                raise DrillError(
                    f"new_request_id_is_fresh could not read the {side} receipts"
                ) from None
            if hit is not None:
                return False
    return True

def verify_retained_receipts(
    engine: Any,
    rows: list[dict],
    *,
    teacher_id: str,
    pepper: str,
    reverified: bool,
    key_version: str,
    identity_basis: str,
) -> dict:
    """Retained-receipt lookup behind the round-5 trusted context.

    The context must come from an independent trusted synthetic verifier:
    the literal ``reverified=True``, a canonical 32-hex teacher, a valid
    synthetic pepper, the exact synthetic key version and the exact
    post-reset identity basis.  Any other marker, including any non-empty
    string, refuses the whole batch before the database is touched.  The
    per-row proof path is reused unchanged from verify_raw_receipts.
    """

    if key_version != _RETAINED_KEY_VERSION:
        raise DrillError(
            "verify_retained_receipts requires key_version 'v14-synthetic-1'"
        )
    if identity_basis != _RETAINED_IDENTITY_BASIS:
        raise DrillError(
            "verify_retained_receipts requires identity_basis "
            "'verified-original-teacher'"
        )
    if reverified is not True:
        raise DrillError("verify_retained_receipts requires the literal reverified=True")
    if not isinstance(teacher_id, str) or not _HEX32.fullmatch(teacher_id):
        raise DrillError("verify_retained_receipts requires a canonical 32-hex teacher")
    if not isinstance(pepper, str) or not pepper:
        raise DrillError("verify_retained_receipts requires a non-empty synthetic pepper")
    return verify_raw_receipts(
        engine, rows, teacher_id=teacher_id, pepper=pepper, reverified=True
    )

def retention_days(oldest_backup_days: int, query_days: int) -> int:
    """Longer of the two retention windows; refuses unclear inputs.

    Pure arithmetic helper: the drill implements no expiry anywhere and
    never cleans up automatically.
    """

    windows = (("oldest_backup_days", oldest_backup_days), ("query_days", query_days))
    for name, value in windows:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise DrillError(f"retention_days requires a non-negative integer {name}")
    return max(int(oldest_backup_days), int(query_days))