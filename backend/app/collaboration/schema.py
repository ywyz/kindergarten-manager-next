"""Static collaboration schema classification.

The manifest is generated from the frozen collaboration migrations on a
dedicated clean database.  The database under test is never used to derive
the expected schema.  The header table is only a cache; it must agree with
both the manifest and the live ``information_schema`` snapshot.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat as stat_module
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

MANIFEST_PATH = Path(__file__).with_name("schema_manifest.json")
CURRENT_VERSION = 15
HEADER_TABLE = "collaboration_schema_migrations"
HEADER_COLUMNS = ("version", "name", "checksum", "db_name", "applied_at")
HEADER_EXPECTED_COLUMNS = (
    {"name": "version", "type": "int", "nullable": False},
    {"name": "name", "type": "varchar(255)", "nullable": False,
     "charset": "utf8mb4", "collation": "utf8mb4_0900_ai_ci"},
    {"name": "checksum", "type": "char(64)", "nullable": False,
     "charset": "utf8mb4", "collation": "utf8mb4_0900_ai_ci"},
    {"name": "db_name", "type": "varchar(255)", "nullable": False,
     "charset": "utf8mb4", "collation": "utf8mb4_0900_ai_ci"},
    {"name": "applied_at", "type": "datetime(6)", "nullable": False,
     "default": "CURRENT_TIMESTAMP(6)", "extra": "DEFAULT_GENERATED"},
)
HEADER_EXPECTED_PRIMARY_KEY = ("version",)
HEADER_DDL = (
    "CREATE TABLE IF NOT EXISTS collaboration_schema_migrations ("
    "version INT NOT NULL, name VARCHAR(255) NOT NULL, checksum CHAR(64) NOT NULL, "
    "db_name VARCHAR(255) NOT NULL, applied_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), "
    "PRIMARY KEY (version)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci"
)
PRIVATE_ROOT_ENV = "KGM_COLLAB_PRIVATE_ROOT"
LEGACY_0014_RECEIPT_TABLE = "teacher_start_over_receipts"
CURRENT_0015_RECEIPT_TABLE = "start_over_receipts"
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass(frozen=True)
class SchemaState:
    name: str
    version: int | None = None
    detail: dict[str, Any] | None = None


def _load_manifest() -> Mapping[str, Any]:
    if not MANIFEST_PATH.is_file():
        raise RuntimeError("schema manifest missing")
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "versions" not in data:
        raise RuntimeError("schema manifest is malformed")
    return data
def _manifest_version(manifest: Mapping[str, Any], version: int) -> Mapping[str, Any]:
    return manifest["versions"][str(version)]


def _expected_versions(manifest: Mapping[str, Any]) -> list[int]:
    return sorted(int(key) for key in manifest["versions"])


def _expected_name(manifest: Mapping[str, Any], version: int) -> str:
    return _manifest_version(manifest, version)["name"]


def _expected_checksum(manifest: Mapping[str, Any], version: int) -> str:
    return _manifest_version(manifest, version)["checksum"]


def _expected_table_set(manifest: Mapping[str, Any], version: int) -> Mapping[str, Any]:
    return _manifest_version(manifest, version)["tables"]


def migration_name(version: int) -> str:
    """File base name for a frozen collaboration migration."""

    return _expected_name(_load_manifest(), version)


def migration_checksum(version: int) -> str:
    """SHA-256 of a frozen collaboration migration file (S archive bytes)."""

    return _expected_checksum(_load_manifest(), version)


def _safe_identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(_IDENTIFIER.match(value))
def _read_snapshot(conn: Any) -> dict[str, Any]:
    db_name = conn.exec_driver_sql("SELECT DATABASE()").scalar()
    if not db_name:
        raise RuntimeError("no database selected")
    table_rows = conn.exec_driver_sql(
        "SELECT TABLE_NAME, ENGINE FROM information_schema.tables "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME"
    ).all()
    violations: list[dict[str, Any]] = []
    tables = {
        row[0]: {"columns": [], "primary_key": [], "foreign_keys": [], "indexes": []}
        for row in table_rows
    }
    for row in table_rows:
        if row[1] != "InnoDB":
            violations.append({"kind": "engine", "table": row[0], "value": row[1]})
    view_count = conn.exec_driver_sql(
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='VIEW'"
    ).scalar()
    if view_count:
        violations.append({"kind": "views", "count": int(view_count)})
    column_rows = conn.exec_driver_sql(
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, "
        "EXTRA, CHARACTER_SET_NAME, COLLATION_NAME FROM information_schema.columns "
        "WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME, ORDINAL_POSITION"
    ).all()
    for row in column_rows:
        if row[0] not in tables:
            continue
        tables[row[0]]["columns"].append(
            {
                "name": row[1], "type": row[2], "nullable": row[3] == "YES",
                "default": row[4], "extra": row[5], "charset": row[6], "collation": row[7],
            }
        )
    primary_rows = conn.exec_driver_sql(
        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.key_column_usage "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_NAME='PRIMARY' "
        "ORDER BY TABLE_NAME, ORDINAL_POSITION"
    ).all()
    for row in primary_rows:
        if row[0] in tables:
            tables[row[0]]["primary_key"].append(row[1])
    foreign_rows = conn.exec_driver_sql(
        "SELECT kcu.TABLE_NAME, kcu.CONSTRAINT_NAME, kcu.COLUMN_NAME, "
        "kcu.REFERENCED_TABLE_NAME, kcu.REFERENCED_COLUMN_NAME, "
        "rc.UPDATE_RULE, rc.DELETE_RULE, "
        "kcu.REFERENCED_TABLE_SCHEMA "
        "FROM information_schema.key_column_usage kcu "
        "JOIN information_schema.referential_constraints rc ON "
        "kcu.CONSTRAINT_SCHEMA=rc.CONSTRAINT_SCHEMA AND "
        "kcu.CONSTRAINT_NAME=rc.CONSTRAINT_NAME AND kcu.TABLE_NAME=rc.TABLE_NAME "
        "WHERE kcu.CONSTRAINT_SCHEMA=DATABASE() AND "
        "kcu.REFERENCED_TABLE_NAME IS NOT NULL "
        "ORDER BY kcu.TABLE_NAME, kcu.CONSTRAINT_NAME, kcu.ORDINAL_POSITION"
    ).all()
    grouped_fks: dict[tuple[str, str], dict[str, Any]] = {}
    for row in foreign_rows:
        if row[7] != db_name:
            violations.append({"kind": "cross_db_fk", "table": row[0], "name": row[1]})
        entry = grouped_fks.setdefault(
            (row[0], row[1]),
            {
                "table": row[0], "name": row[1], "columns": [],
                "referenced_table": row[3], "referenced_columns": [],
                "on_update": row[5], "on_delete": row[6],
            },
        )
        entry["columns"].append(row[2])
        entry["referenced_columns"].append(row[4])
    for (table_name, _), entry in grouped_fks.items():
        tables[table_name]["foreign_keys"].append(entry)
    index_rows = conn.exec_driver_sql(
        "SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME, NON_UNIQUE, INDEX_TYPE, SUB_PART "
        "FROM information_schema.statistics WHERE TABLE_SCHEMA=DATABASE() "
        "ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX"
    ).all()
    grouped_indexes: dict[tuple[str, str], dict[str, Any]] = {}
    prefix_seen = False
    for row in index_rows:
        if row[5] is not None and not prefix_seen:
            violations.append({"kind": "prefix_index", "table": row[0], "name": row[1]})
            prefix_seen = True
        entry = grouped_indexes.setdefault(
            (row[0], row[1]),
            {"name": row[1], "columns": [], "unique": not bool(int(row[3])), "type": row[4]},
        )
        entry["columns"].append(row[2])
    for (table_name, _), entry in grouped_indexes.items():
        tables[table_name]["indexes"].append(entry)
    header_present = HEADER_TABLE in tables
    header_rows: list[dict[str, Any]] = []
    if header_present:
        header_names = [column["name"] for column in tables[HEADER_TABLE]["columns"]]
        raw_rows = conn.exec_driver_sql(f"SELECT * FROM `{HEADER_TABLE}` LIMIT 2").all()
        header_rows = [dict(zip(header_names, row)) for row in raw_rows]
    return {
        "db_name": db_name,
        "tables": tables,
        "header": {"present": header_present, "rows": header_rows},
        "violations": violations,
    }


def fetch_schema_snapshot(engine: Any) -> dict[str, Any]:
    """Return a normalized snapshot of the live collaboration schema."""

    with engine.connect() as conn:
        return _read_snapshot(conn)
def _match_version(manifest: Mapping[str, Any], actual: Mapping[str, Any]) -> tuple[Any, dict[str, Any]]:
    versions = _expected_versions(manifest)
    for version in reversed(versions):
        expected = _expected_table_set(manifest, version)
        if set(actual) == set(expected) and all(actual[name] == expected[name] for name in expected):
            return version, {}
    best = versions[-1]
    expected = _expected_table_set(manifest, best)
    return None, {
        "missing": sorted(set(expected) - set(actual)),
        "extra": sorted(set(actual) - set(expected)),
    }


def _check_header_structure(header_table: Mapping[str, Any]) -> dict[str, Any] | None:
    columns = header_table["columns"]
    if len(columns) != len(HEADER_EXPECTED_COLUMNS):
        return {"columns": len(columns), "expected": len(HEADER_EXPECTED_COLUMNS)}
    for i, (expected, actual) in enumerate(zip(HEADER_EXPECTED_COLUMNS, columns)):
        if actual["name"] != expected["name"]:
            return {"column": i, "name": actual["name"], "expected": expected["name"]}
        if actual["type"] != expected["type"]:
            return {"column": i, "name": actual["name"], "type": actual["type"], "expected": expected["type"]}
        if actual["nullable"] != expected["nullable"]:
            return {"column": i, "name": actual["name"], "nullable": actual["nullable"], "expected": expected["nullable"]}
        if expected.get("charset") is not None and actual.get("charset") != expected["charset"]:
            return {"column": i, "name": actual["name"], "charset": actual.get("charset"), "expected": expected["charset"]}
        if expected.get("collation") is not None and actual.get("collation") != expected["collation"]:
            return {"column": i, "name": actual["name"], "collation": actual.get("collation"), "expected": expected["collation"]}
        if actual.get("default") != expected.get("default"):
            return {"column": i, "name": actual["name"], "default": actual.get("default"), "expected": expected.get("default")}
        if actual.get("extra") != expected.get("extra", ""):
            return {"column": i, "name": actual["name"], "extra": actual.get("extra"), "expected": expected.get("extra", "")}
    pk = tuple(header_table["primary_key"])
    if pk != HEADER_EXPECTED_PRIMARY_KEY:
        return {"primary_key": list(pk), "expected": list(HEADER_EXPECTED_PRIMARY_KEY)}
    non_pk_indexes = [idx for idx in header_table.get("indexes", []) if idx["name"] != "PRIMARY"]
    if non_pk_indexes:
        return {"extra_indexes": [idx["name"] for idx in non_pk_indexes]}
    if header_table.get("foreign_keys"):
        return {"extra_foreign_keys": [fk["name"] for fk in header_table["foreign_keys"]]}
    return None
def classify_collaboration_schema(snapshot: Mapping[str, Any]) -> SchemaState:
    """Classify a normalized snapshot against the static manifest."""

    manifest = _load_manifest()
    violations = snapshot.get("violations") or []
    if violations:
        return SchemaState("partial_ddl", None, {"violations": violations[:5]})
    header_present = HEADER_TABLE in snapshot["tables"]
    if header_present:
        header_error = _check_header_structure(snapshot["tables"][HEADER_TABLE])
        if header_error is not None:
            return SchemaState("invalid_header", None, header_error)
    actual = {name: table for name, table in snapshot["tables"].items() if name != HEADER_TABLE}
    if not actual:
        if header_present:
            return SchemaState("partial_ddl", None, {"note": "header without business tables"})
        return SchemaState("empty", None)
    matched, detail = _match_version(manifest, actual)
    if matched is None:
        return SchemaState("partial_ddl", None, detail)
    if not header_present:
        return SchemaState(f"headless_{matched:04d}", matched)
    rows = snapshot["header"]["rows"]
    if len(rows) != 1:
        return SchemaState("invalid_header", matched, {"rows": len(rows)})
    row = rows[0]
    version_value = row.get("version")
    if version_value != matched:
        if isinstance(version_value, int) and version_value > CURRENT_VERSION:
            return SchemaState("future_version", version_value, {"db_name": row.get("db_name")})
        if version_value not in _expected_versions(manifest):
            return SchemaState("unknown_version", version_value, {"db_name": row.get("db_name")})
        return SchemaState("invalid_header", matched, {"version": version_value})
    if row.get("db_name") != snapshot["db_name"]:
        return SchemaState("invalid_header", matched, {"db_name": row.get("db_name")})
    if row.get("name") != _expected_name(manifest, matched):
        return SchemaState("invalid_header", matched, {"name": row.get("name")})
    if row.get("checksum") != _expected_checksum(manifest, matched):
        return SchemaState("checksum_mismatch", matched, {"checksum": row.get("checksum")})
    if matched == 14:
        return SchemaState("legacy_0014", 14)
    return SchemaState("current_0015", 15)
def _orphan_check(conn: Any, fk: Mapping[str, Any]) -> bool:
    child = fk["table"]
    parent = fk["referenced_table"]
    child_columns = fk["columns"]
    parent_columns = fk["referenced_columns"]
    if not _safe_identifier(child) or not _safe_identifier(parent):
        return False
    if not all(_safe_identifier(column) for column in child_columns + parent_columns):
        return False
    exists = conn.exec_driver_sql(f"SELECT 1 FROM `{child}` LIMIT 1").first()
    if exists is None:
        return False
    join = " AND ".join(f"c.`{c}` = p.`{p}`" for c, p in zip(child_columns, parent_columns))
    where = " AND ".join(f"c.`{c}` IS NOT NULL" for c in child_columns)
    sql = (
        f"SELECT 1 FROM `{child}` c LEFT JOIN `{parent}` p ON {join} "
        f"WHERE {where} AND p.`{parent_columns[0]}` IS NULL LIMIT 1"
    )
    return conn.exec_driver_sql(sql).first() is not None


def _find_orphans(conn: Any, version: int) -> list[dict[str, Any]]:
    manifest = _load_manifest()
    orphans = []
    for table_name, table in _expected_table_set(manifest, version).items():
        for fk in table["foreign_keys"]:
            if _orphan_check(conn, fk):
                orphans.append({"table": table_name, "name": fk["name"]})
    return orphans
def inspect_collaboration_schema(engine: Any) -> SchemaState:
    """Classify a live engine against the static manifest."""

    try:
        with engine.connect() as conn:
            snapshot = _read_snapshot(conn)
            state = classify_collaboration_schema(snapshot)
            if state.name in {"current_0015", "legacy_0014"}:
                orphans = _find_orphans(conn, state.version)
                if orphans:
                    state = SchemaState("orphan_rows", state.version, {"orphans": orphans})
    except Exception as exc:
        return SchemaState("unreadable", None, {"error_class": type(exc).__name__})
    return state


def validate_private_root(raw: str | None = None) -> Path:
    """Validate an existing, absolute, link-free, self-owned, private directory."""

    value = raw if raw is not None else os.environ.get(PRIVATE_ROOT_ENV, "")
    if not value:
        raise RuntimeError(f"{PRIVATE_ROOT_ENV} is required")
    path = Path(value)
    if not path.is_absolute():
        raise RuntimeError(f"{PRIVATE_ROOT_ENV} must be absolute")
    if not path.is_dir():
        raise RuntimeError(f"{PRIVATE_ROOT_ENV} must be an existing directory")
    if str(path.resolve()) != str(path):
        raise RuntimeError(f"{PRIVATE_ROOT_ENV} must not contain links")
    info = path.stat()
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise RuntimeError(f"{PRIVATE_ROOT_ENV} must be owned by self")
    if info.st_mode & (stat_module.S_IRWXG | stat_module.S_IRWXO):
        raise RuntimeError(f"{PRIVATE_ROOT_ENV} must be private")
    return path