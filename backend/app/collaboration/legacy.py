"""Callable plan-B paths for legacy 0014 compatibility.

Real install, census triage, backup restore with reconciliation, gated
upgrade and the read-only retained-receipt lookup.  Every function runs
against real engines or refuses; none consults a drill flag.  The frozen
migration bytes are re-verified before any statement is applied, the
legacy database is only ever read (SELECT) by these paths, and the
restored copy keeps the original header verbatim so it can never serve
as the live database.

The upgrade never touches the source: one physical target connection
holds the registration lock across rebuild, final verification, the 0015
shape conversion and the header write.  Early migrations 0001..0013 are
located by their unique four-digit prefix in the local
migrations_collaboration/mysql directory; 0014 and 0015 come from the
frozen manifest.  No DROP is ever executed: an empty install builds the
0015 receipts table from the original script's CREATE statement only,
and a zero-receipt upgrade rebuilds the target business from a verified
independent backup and creates the new receipts table the same way.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from .drill import (
    _HEX32,
    _MISSING,
    _REGISTER_LOCK,
    _business_state,
    _canonical_request_id,
    _legacy_row_count,
    _lock_business_tables,
    _parsed_result,
    _rows_backup_digest,
    _valid_result,
    _verify_frozen_sql,
    _verify_seed_baseline,
)
from .errors import CollaborationError
from .schema import (
    HEADER_DDL,
    HEADER_TABLE,
    LEGACY_0014_RECEIPT_TABLE,
    _find_orphans,
    _load_manifest,
    _read_snapshot,
    classify_collaboration_schema,
)
from .security import digest_bearer_token
from .start_over import StartOverReceipt

_LEGACY_STATES = ("headless_0014", "legacy_0014")
_HEADER_STATES = ("headless_0015", "current_0015")
_EARLY_PREFIXES = range(1, 14)
_MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[2]
    / "migrations_collaboration"
    / "mysql"
)
_LOCK_TIMEOUT = 10

def _identity(conn: Any) -> tuple[str, str]:
    """Server identity of one connection: server uuid plus database name."""

    server_uuid = conn.exec_driver_sql("SELECT @@server_uuid").scalar()
    database = conn.exec_driver_sql("SELECT DATABASE()").scalar()
    if not server_uuid or not database:
        raise CollaborationError(503, "LEGACY_IDENTITY_UNKNOWN", "数据库身份不可读")
    return (str(server_uuid), str(database))


def _snapshot_of(engine: Any):
    with engine.connect() as conn:
        return _read_snapshot(conn)


def _manifest_entry(version: int) -> tuple[str, str]:
    data = _load_manifest()["versions"][str(version)]
    return (data["name"], data["checksum"])


def _frozen_file(version: int) -> Path:
    name, _ = _manifest_entry(version)
    path = _MIGRATIONS_DIR / f"{name}.sql"
    if not path.is_file():
        raise CollaborationError(
            503, "LEGACY_MIGRATIONS_MISSING", f"冻结迁移 {name}.sql 缺失",
        )
    return path


def _apply_early(conn: Any) -> None:
    """Apply frozen 0001..0013 statements on the given connection."""

    for path in _early_files():
        for statement in _statements(path.read_text(encoding="utf-8-sig")):
            conn.exec_driver_sql(statement)


def _apply_frozen(conn: Any, version: int) -> None:
    """Apply a manifest-verified migration file verbatim (0014 only)."""

    _verify_frozen_sql()
    path = _frozen_file(version)
    for statement in _statements(path.read_text(encoding="utf-8-sig")):
        conn.exec_driver_sql(statement)


def _apply_0015_create_only(conn: Any) -> None:
    """Create the 0015 receipts table from its CREATE part; never DROP."""

    _verify_frozen_sql()
    text = _frozen_file(15).read_text(encoding="utf-8-sig")
    created = 0
    for statement in _statements(text):
        if "DROP TABLE" in statement.upper():
            continue
        conn.exec_driver_sql(statement)
        created += 1
    if created != 1:
        raise CollaborationError(
            503, "LEGACY_MIGRATIONS_MISSING", "0015 建表语句不唯一",
        )


def _write_header_row(
    conn: Any, version: int, name: str, checksum: str, db_name: str
) -> None:
    """Write one verified version row on the given connection."""

    conn.exec_driver_sql(HEADER_DDL)
    conn.exec_driver_sql(
        f"INSERT INTO `{HEADER_TABLE}` (version, name, checksum, db_name) "
        f"VALUES (%s, %s, %s, %s)",
        (version, name, checksum, db_name),
    )


def _statements(text: str) -> list[str]:
    """Split a frozen SQL file into executable statements."""

    cleaned = "\n".join(
        line for line in text.splitlines()
        if not line.lstrip().startswith("--")
    )
    return [part.strip() for part in cleaned.split(";") if part.strip()]


def _early_files() -> list[Path]:
    """Frozen 0001..0013 files by unique four-digit prefix, in order."""

    found: dict[int, Path] = {}
    pattern = re.compile(r"^(\d{4})_.+\.sql$")
    for path in sorted(_MIGRATIONS_DIR.iterdir()):
        match = pattern.match(path.name)
        if match is None:
            continue
        prefix = int(match.group(1))
        if prefix in _EARLY_PREFIXES:
            if prefix in found:
                raise CollaborationError(
                    503, "LEGACY_MIGRATIONS_AMBIGUOUS",
                    f"迁移前缀 {prefix:04d} 不唯一",
                )
            found[prefix] = path
    missing = [p for p in _EARLY_PREFIXES if p not in found]
    if missing:
        raise CollaborationError(
            503, "LEGACY_MIGRATIONS_MISSING",
            f"缺少早期迁移文件 {missing}",
        )
    return [found[prefix] for prefix in _EARLY_PREFIXES]


def install_collaboration(
    engine: Any, *, to_version: int = 15, with_header: bool = True
) -> dict:
    """Install the frozen schema on a strictly empty target database.

    One physical connection holds the registration lock across every
    statement, the final verification and the header write.  Early
    migrations 0001..0013 run by unique four-digit prefix, 0014 by
    manifest bytes, and the 0015 receipts table is created from the
    original script's CREATE part only: no DROP ever runs and the empty
    install is fully verified before the header row is written.
    """

    _verify_frozen_sql()
    if to_version not in (14, 15):
        raise CollaborationError(422, "LEGACY_INSTALL_INVALID", "目标版本不支持")
    name, checksum = _manifest_entry(to_version)
    with engine.connect() as conn:
        try:
            acquired = conn.exec_driver_sql(
                f"SELECT GET_LOCK({_REGISTER_LOCK!r}, {_LOCK_TIMEOUT})"
            ).scalar()
            if acquired != 1:
                raise CollaborationError(503, "LEGACY_REGISTER_LOCKED", "登记锁未取得")
            created = _install_locked(conn, to_version, name, checksum, with_header)
            released = conn.exec_driver_sql(
                f"SELECT RELEASE_LOCK({_REGISTER_LOCK!r})"
            ).scalar()
            if released != 1:
                raise CollaborationError(503, "LEGACY_REGISTER_LOCKED", "释放锁未确认")
            return {"ok": True, "version": to_version, "header": created}
        except BaseException:
            conn.invalidate()
            raise


def _install_locked(
    conn: Any,
    to_version: int,
    name: str,
    checksum: str,
    with_header: bool,
) -> bool:
    """Install body on a locked connection; caller handles release/close."""

    tables = conn.exec_driver_sql("SHOW TABLES").all()
    if tables:
        raise CollaborationError(409, "LEGACY_INSTALL_REFUSED", "目标不是零表空库")
    _apply_early(conn)
    if to_version == 14:
        _apply_frozen(conn, 14)
    else:
        _apply_0015_create_only(conn)
    conn.commit()
    state = classify_collaboration_schema(_read_snapshot(conn))
    want = "headless_0015" if to_version == 15 else "headless_0014"
    if state.name != want:
        raise CollaborationError(
            409, "LEGACY_INSTALL_REFUSED", f"安装后状态 {state.name} 不是 {want}"
        )
    if _find_orphans(conn, to_version):
        raise CollaborationError(409, "LEGACY_INSTALL_REFUSED", "安装后存在孤儿行")
    _verify_seed_baseline(conn, f"legacy install v{to_version:04d}")
    if not with_header:
        return False
    real_db = conn.exec_driver_sql("SELECT DATABASE()").scalar()
    _write_header_row(conn, to_version, name, checksum, real_db)
    conn.commit()
    fresh = classify_collaboration_schema(_read_snapshot(conn))
    done = "current_0015" if to_version == 15 else "legacy_0014"
    if fresh.name != done:
        raise CollaborationError(
            409, "LEGACY_INSTALL_REFUSED", f"登记后 {fresh.name} 不是 {done}"
        )
    return True

def restore_backup(
    source_engine: Any, target_engine: Any, *, version: int
) -> dict:
    """Rebuild a verified source into a strictly empty target database.

    Identity is server uuid plus database name: the same database over
    two connections, or the same name on one server, refuses.  The same
    name on a different server is a different database and the real
    reconciliation below still runs.  The target must be empty; the
    restored copy keeps the original header verbatim.  On any failure
    the foreign-key session flag is restored and the target connection
    is invalidated so a half-restored connection never returns to the
    pool.
    """

    _verify_frozen_sql()
    if version not in (14, 15):
        raise CollaborationError(422, "LEGACY_RESTORE_INVALID", "版本不支持")
    with source_engine.connect() as source_conn:
        with target_engine.connect() as target_conn:
            try:
                return _restore_body(source_conn, target_conn, version)
            except BaseException:
                try:
                    target_conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1")
                except Exception:
                    pass
                target_conn.invalidate()
                raise

def _restore_body(source_conn: Any, target_conn: Any, version: int) -> dict:
    """Restore body on open connections; caller handles hygiene."""

    if _identity(source_conn) == _identity(target_conn):
        raise CollaborationError(409, "LEGACY_RESTORE_SAME_DB", "源与目标是同一数据库")
    source_state = classify_collaboration_schema(_read_snapshot(source_conn))
    legal = _LEGACY_STATES if version == 14 else _HEADER_STATES
    if source_state.name not in legal:
        raise CollaborationError(
            409, "LEGACY_RESTORE_REFUSED", f"源状态 {source_state.name} 不受支持"
        )
    target_state = classify_collaboration_schema(_read_snapshot(target_conn))
    if target_state.name != "empty":
        raise CollaborationError(409, "LEGACY_RESTORE_REFUSED", "恢复目标不是空库")
    if _find_orphans(source_conn, version):
        raise CollaborationError(409, "LEGACY_RESTORE_REFUSED", "源存在孤儿行")
    _verify_seed_baseline(source_conn, f"legacy restore v{version:04d}")
    business = _business_state(source_conn, version)
    header_present = HEADER_TABLE in _read_snapshot(source_conn)["tables"]
    header_rows = (
        source_conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}`").all()
        if header_present
        else []
    )
    target_conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=0")
    for table, (ddl, rows) in business.items():
        target_conn.exec_driver_sql(ddl)
        for row in rows:
            placeholders = ", ".join(["%s"] * len(row))
            target_conn.exec_driver_sql(
                f"INSERT INTO `{table}` VALUES ({placeholders})", tuple(row)
            )
    if header_present:
        header_ddl = source_conn.exec_driver_sql(
            f"SHOW CREATE TABLE `{HEADER_TABLE}`"
        ).one()[1]
        target_conn.exec_driver_sql(header_ddl)
        for row in header_rows:
            placeholders = ", ".join(["%s"] * len(row))
            target_conn.exec_driver_sql(
                f"INSERT INTO `{HEADER_TABLE}` VALUES ({placeholders})",
                tuple(row),
            )
    target_conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1")
    target_conn.commit()
    if _find_orphans(target_conn, version):
        raise CollaborationError(409, "LEGACY_RESTORE_REFUSED", "恢复后存在孤儿行")
    restored = _business_state(target_conn, version)
    if set(restored) != set(business):
        raise CollaborationError(409, "LEGACY_RESTORE_REFUSED", "恢复表集不一致")
    for table in business:
        if business[table] != restored[table]:
            raise CollaborationError(409, "LEGACY_RESTORE_REFUSED", f"恢复后 {table} 不一致")
    digest = _rows_backup_digest(target_conn, version)
    if _business_state(source_conn, version) != restored:
        raise CollaborationError(409, "LEGACY_RESTORE_REFUSED", "源数据已漂移")
    if header_present:
        copied = target_conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}`").all()
        if sorted(copied, key=repr) != sorted(header_rows, key=repr):
            raise CollaborationError(409, "LEGACY_RESTORE_REFUSED", "原头未逐字保留")
    result = {
        "ok": True,
        "digest": digest,
        "version": version,
        "legacy_rows": None,
        "header_copied": header_present,
    }
    if version == 14:
        count = _legacy_row_count(target_conn, "legacy restore")
        result["legacy_rows"] = count
        result["route"] = "normal" if count == 0 else "readonly"
    return result

def upgrade_to_0015(
    source_engine: Any,
    backup_engine: Any,
    target_engine: Any,
    *,
    stop_confirmed: bool,
) -> dict:
    """Upgrade a zero-receipt 0014 source via an independent backup.

    The source database is never written and never carries the DROP: the
    caller must first take a full independent backup with restore_backup
    and pass it here.  One physical target connection holds the
    registration lock across the whole window.  The gate substantively
    re-verifies, before any statement runs, that source, backup and the
    approved target are three different databases (real server uuid plus
    database name), that a stop-write acknowledgement was given, that the
    backup matches the live source in row count, structure and every
    row, and that the target is empty.  The target business is rebuilt
    from the backup headlessly, the new receipts table is created from
    the original 0015 CREATE part, everything is re-verified on fresh
    reads, and only then the new version row is written and the target
    reopens as current_0015.  A legacy source with any receipt never
    upgrades and no DROP ever runs anywhere.
    """

    _verify_frozen_sql()
    if stop_confirmed is not True:
        raise CollaborationError(409, "LEGACY_UPGRADE_STOP_WRITE_REQUIRED", "停写确认缺失")
    with target_engine.connect() as target_conn:
        try:
            acquired = target_conn.exec_driver_sql(
                f"SELECT GET_LOCK({_REGISTER_LOCK!r}, {_LOCK_TIMEOUT})"
            ).scalar()
            if acquired != 1:
                raise CollaborationError(503, "LEGACY_REGISTER_LOCKED", "登记锁未取得")
            with source_engine.connect() as source_conn:
                with backup_engine.connect() as backup_conn:
                    result = _upgrade_locked(source_conn, backup_conn, target_conn)
            released = target_conn.exec_driver_sql(
                f"SELECT RELEASE_LOCK({_REGISTER_LOCK!r})"
            ).scalar()
            if released != 1:
                raise CollaborationError(503, "LEGACY_REGISTER_LOCKED", "释放锁未确认")
            return result
        except BaseException:
            target_conn.invalidate()
            raise

def _upgrade_locked(source_conn: Any, backup_conn: Any, target_conn: Any) -> dict:
    """Upgrade body on the locked target connection with header lock."""

    if len({
        _identity(source_conn), _identity(backup_conn), _identity(target_conn)
    }) != 3:
        raise CollaborationError(
            409, "LEGACY_UPGRADE_SAME_DB",
            "备份、源与获准目标必须是三个不同数据库",
        )
    source_state = classify_collaboration_schema(_read_snapshot(source_conn))
    source_db = _identity(source_conn)[1]
    backup_state = classify_collaboration_schema(_read_snapshot(backup_conn))
    if source_state.name not in _LEGACY_STATES:
        raise CollaborationError(
            409, "LEGACY_UPGRADE_REFUSED",
            f"源状态 {source_state.name} 不可升级",
        )
    target_state = classify_collaboration_schema(_read_snapshot(target_conn))
    if target_state.name != "empty":
        raise CollaborationError(
            409, "LEGACY_TARGET_NOT_EMPTY", "获准目标不是空库"
        )
    header_present, header_rows, header_ddl = _verify_source_backup_header(
        source_conn, backup_conn, source_state, backup_state, source_db
    )
    _verify_census_and_backup(source_conn, backup_conn)
    backup_business = _business_state(backup_conn, 14)
    _rebuild_target_business(target_conn, backup_conn, backup_business)
    return _verify_and_register_header(
        source_conn, backup_conn, target_conn, backup_business,
        source_state, source_db, header_present, header_rows, header_ddl,
    )


def _verify_source_backup_header(source_conn, backup_conn, source_state, backup_state, source_db) -> tuple:
    """Verify source legal header and backup verbatim copy.

    Identity was already checked upstream: the three (server_uuid,
    db_name) pairs are distinct.  The backup of a header-carrying source
    classifies differently by where it lives: on a different name it is
    invalid_header(version=14, detail={"db_name": source_db}); on the
    same name on a different server instance it is legacy_0014.  Both
    shapes must pass the full verbatim comparison below; nothing returns
    early.
    """

    header_present = HEADER_TABLE in _read_snapshot(source_conn)["tables"]
    if header_present:
        if source_state.name != "legacy_0014" or source_state.version != 14:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"源头状态 {source_state.name}/{source_state.version}")
        backup_db = _identity(backup_conn)[1]
        same_name = backup_db == source_db
        if same_name:
            if backup_state.name != "legacy_0014" or backup_state.version != 14:
                raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"同异实例备份头 {backup_state.name}/{backup_state.version}")
        else:
            if backup_state.name != "invalid_header" or backup_state.version != 14:
                raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"异名备份头 {backup_state.name}/{backup_state.version}")
            if backup_state.detail != {"db_name": source_db}:
                raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"备份头库名 {backup_state.detail}")
        source_rows = source_conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}`").all()
        source_ddl = source_conn.exec_driver_sql(f"SHOW CREATE TABLE `{HEADER_TABLE}`").one()[1]
        if HEADER_TABLE not in _read_snapshot(backup_conn)["tables"]:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "备份缺少头表")
        backup_rows = backup_conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}`").all()
        backup_ddl = backup_conn.exec_driver_sql(f"SHOW CREATE TABLE `{HEADER_TABLE}`").one()[1]
        if sorted(backup_rows, key=repr) != sorted(source_rows, key=repr):
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "备份头行不一致")
        if backup_ddl != source_ddl:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "备份头DDL不一致")
        return True, source_rows, source_ddl
    if source_state.name != "headless_0014":
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"无头源状态 {source_state.name}")
    if HEADER_TABLE in _read_snapshot(backup_conn)["tables"]:
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "无头源备份不应带头")
    if backup_state.name != "headless_0014":
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"无头备份状态 {backup_state.name}")
    return False, [], ""


def _verify_locked_header(source_conn, backup_conn, target_conn, backup_business) -> None:
    """Verify empty header structure inside the lock window."""
    state = classify_collaboration_schema(_read_snapshot(target_conn))
    if state.name != "invalid_header" or state.version != 15 or state.detail != {"rows": 0}:
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"空头 {state.name}/{state.version}/{state.detail}")
    if _find_orphans(target_conn, 15):
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "空头孤儿行")
    _verify_seed_baseline(target_conn, "legacy upgrade header lock")
    expected = {k: v for k, v in backup_business.items() if k != LEGACY_0014_RECEIPT_TABLE}
    restored = _business_state(target_conn, 15)
    if restored["start_over_receipts"][1]:
        raise CollaborationError(409, "LEGACY_ROWS_PRESENT", "目标新回执表非空")
    for table, rows_pair in restored.items():
        if table == LEGACY_0014_RECEIPT_TABLE:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "目标不应存在旧回执表")
        if table == "start_over_receipts":
            continue
        if table not in expected:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"目标多出 {table}")
        if rows_pair != expected[table]:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"目标 {table} 与备份不一致")
    if set(restored) - {"start_over_receipts"} != set(expected):
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "目标表集不一致")
def _verify_source_backup_fresh(source_conn, backup_conn, frozen_source_business, source_header_present, source_header_rows, source_header_ddl, source_db, backup_business) -> None:
    """Fresh-read both read-only sources after ending their old views."""
    source_conn.rollback()
    backup_conn.rollback()
    source_state = classify_collaboration_schema(_read_snapshot(source_conn))
    if source_state.name not in _LEGACY_STATES:
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"源新鲜读状态 {source_state.name}")
    if _business_state(source_conn, 14) != frozen_source_business:
        raise CollaborationError(409, "LEGACY_UPGRADE_STALE_BACKUP", "源已漂移")
    backup_state = classify_collaboration_schema(_read_snapshot(backup_conn))
    if backup_state.name not in _LEGACY_STATES and backup_state.name != "invalid_header":
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"备份新鲜读状态 {backup_state.name}")
    if _business_state(backup_conn, 14) != backup_business:
        raise CollaborationError(409, "LEGACY_UPGRADE_STALE_BACKUP", "备份已漂移")
    backup_state = classify_collaboration_schema(_read_snapshot(backup_conn))
    source_state = classify_collaboration_schema(_read_snapshot(source_conn))
    _verify_source_backup_header(source_conn, backup_conn, source_state, backup_state, source_db)
    if source_header_present:
        rows = source_conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}`").all()
        if sorted(rows, key=repr) != sorted(source_header_rows, key=repr):
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "源头行已漂移")
        ddl = source_conn.exec_driver_sql(f"SHOW CREATE TABLE `{HEADER_TABLE}`").one()[1]
        if ddl != source_header_ddl:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "源头DDL已漂移")
    else:
        if HEADER_TABLE in _read_snapshot(source_conn)["tables"]:
            raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "无头源出现头表")
def _verify_and_register_header(source_conn, backup_conn, target_conn, backup_business, source_state, source_db, source_header_present, source_header_rows, source_header_ddl) -> dict:
    """Create the empty header, lock, verify everything, then INSERT."""
    source_business = _business_state(source_conn, 14)
    target_conn.exec_driver_sql(HEADER_DDL)
    target_conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    _lock_business_tables(target_conn, 15)
    target_conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}` FOR UPDATE")
    _verify_locked_header(source_conn, backup_conn, target_conn, backup_business)
    _verify_source_backup_fresh(source_conn, backup_conn, source_business, source_header_present, source_header_rows, source_header_ddl, source_db, backup_business)
    real_db = target_conn.exec_driver_sql("SELECT DATABASE()").scalar()
    name, checksum = _manifest_entry(15)
    target_conn.exec_driver_sql(f"INSERT INTO `{HEADER_TABLE}` (version, name, checksum, db_name) VALUES (%s, %s, %s, %s)", (15, name, checksum, real_db))
    _verify_source_backup_fresh(source_conn, backup_conn, source_business, source_header_present, source_header_rows, source_header_ddl, source_db, backup_business)
    target_conn.commit()
    fresh = classify_collaboration_schema(_read_snapshot(target_conn))
    if fresh.name != "current_0015":
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", f"提交后 {fresh.name} 不是 current_0015")
    return {"ok": True, "route": "normal", "source_rows": 0, "digest": digest_of_state(backup_business), "database": real_db}
def _insert_header_row(conn, version, name, checksum, db_name) -> None:
    """INSERT only; the empty header table was created by the DDL."""
    conn.exec_driver_sql(f"INSERT INTO `{HEADER_TABLE}` (version, name, checksum, db_name) VALUES (%s, %s, %s, %s)", (version, name, checksum, db_name))
def digest_of_state(business: dict) -> str:
    import hashlib
    return hashlib.sha256(repr(sorted(business.items())).encode("utf-8")).hexdigest()
def _verify_census_and_backup(source_conn, backup_conn) -> None:
    source_rows = _legacy_row_count(source_conn, "legacy upgrade source")
    backup_rows = _legacy_row_count(backup_conn, "legacy upgrade backup")
    if source_rows != backup_rows:
        raise CollaborationError(409, "LEGACY_UPGRADE_STALE_BACKUP", "备份与源回执数不符")
    if source_rows != 0:
        raise CollaborationError(409, "LEGACY_ROWS_PRESENT", "旧库存在回执，禁止升级删表")
    if _business_state(source_conn, 14) != _business_state(backup_conn, 14):
        raise CollaborationError(409, "LEGACY_UPGRADE_STALE_BACKUP", "备份结构与行已漂移")
    if _find_orphans(backup_conn, 14):
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "备份存在孤儿行")
    _verify_seed_baseline(backup_conn, "legacy upgrade backup")
def _rebuild_target_business(target_conn, backup_conn, backup_business) -> None:
    copied_tables = [table for table in backup_business if table != LEGACY_0014_RECEIPT_TABLE]
    if len(copied_tables) != 24:
        raise CollaborationError(409, "LEGACY_UPGRADE_REFUSED", "备份业务表数不符")
    if backup_business[LEGACY_0014_RECEIPT_TABLE][1]:
        raise CollaborationError(409, "LEGACY_ROWS_PRESENT", "备份存在旧回执")
    target_conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=0")
    for table in copied_tables:
        ddl, rows = backup_business[table]
        target_conn.exec_driver_sql(ddl)
        for row in rows:
            placeholders = ", ".join(["%s"] * len(row))
            target_conn.exec_driver_sql(f"INSERT INTO `{table}` VALUES ({placeholders})", tuple(row))
    target_conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1")
    _apply_0015_create_only(target_conn)
    target_conn.commit()
def legacy_id_taken(legacy_engine, request_id) -> bool:
    if not _canonical_request_id(request_id):
        raise CollaborationError(422, "START_OVER_REQUEST_INVALID", "重新开始请求标识无效")
    with legacy_engine.connect() as conn:
        hit = conn.exec_driver_sql(f"SELECT 1 FROM `{LEGACY_0014_RECEIPT_TABLE}` WHERE request_id = %s LIMIT 1", (request_id,)).first()
        return hit is not None

def allocate_fresh_request_id(current_session, legacy_engine = None, *, attempts = 8) -> str:
    for _ in range(attempts):
        candidate = str(uuid.uuid4())
        if current_session.get(StartOverReceipt, candidate) is not None:
            continue
        if legacy_engine is not None and legacy_id_taken(legacy_engine, candidate):
            continue
        return candidate
    raise CollaborationError(503, "START_OVER_REQUEST_ALLOCATION_FAILED", "新号分配暂时不可用")
def lookup_legacy_receipt(legacy_engine, *, teacher_ref, request_id, request_fingerprint, verify_token, key_version, token_pepper) -> dict | None:
    """Read-only retained-receipt lookup for one verified original teacher."""
    if not _canonical_request_id(request_id):
        return None
    if not isinstance(teacher_ref, str) or not _HEX32.fullmatch(teacher_ref):
        return None
    if not key_version or not verify_token or not request_fingerprint:
        return None
    with legacy_engine.connect() as conn:
        state = classify_collaboration_schema(_read_snapshot(conn))
        if state.name not in _LEGACY_STATES:
            raise CollaborationError(409, "LEGACY_LOOKUP_REFUSED", f"旧库状态 {state.name} 不可查")
        if _find_orphans(conn, 14):
            raise CollaborationError(409, "LEGACY_LOOKUP_REFUSED", "旧库存在孤儿行")
        row = conn.exec_driver_sql(f"SELECT verify_hash, request_fingerprint, result_json FROM `{LEGACY_0014_RECEIPT_TABLE}` WHERE teacher_id = %s AND request_id = %s LIMIT 1", (teacher_ref, request_id)).first()
    if row is None:
        return None
    stored_hash, stored_fingerprint, result_json = row[0], row[1], row[2]
    if stored_fingerprint != request_fingerprint:
        return None
    if digest_bearer_token(verify_token, token_pepper) != stored_hash:
        return None
    parsed = _parsed_result(result_json)
    if parsed is _MISSING:
        return None
    return _valid_result(parsed)
