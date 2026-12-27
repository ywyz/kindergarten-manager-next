"""Strict structure verification for the joint P3-close databases.

The plain 0015 scan (``app.collaboration.schema``) stays untouched.  This
module validates the approved isolated extension (0016+0017 and 0005) and
the kindergarten 0001..0004 schema with EXACT table sets, EXACT column sets,
primary keys and required constraints.  The collaboration scan always reads
an explicitly named database (never ``DATABASE()``), so it can run from the
garden connection during restore/rebind.  Nothing here creates a table.
"""

from __future__ import annotations

from sqlalchemy import text

from .anchor import _qt, unavailable

COLLAB_EXTENSION_EXPECTED = {
    "garden_links": {
        "primary_key": ("teacher_id",),
        "columns": ("teacher_id", "site", "kindergarten", "account",
                    "linked_at"),
        "foreign_keys": ((("teacher_id",), "teachers", ("id",)),),
        "unique": (),
    },
    "garden_anchor": {
        "primary_key": ("anchor_id",),
        "columns": ("anchor_id", "generation", "manifest_fp",
                    "instance_uuid", "db_name", "links_fp", "created_at"),
        "foreign_keys": (),
        "unique": (),
    },
}
GARDEN_EXTENSION_EXPECTED = {
    "kg_garden_link": {
        "primary_key": ("teacher_ref",),
        "columns": ("teacher_ref", "account", "account_id", "site",
                    "kindergarten", "teacher", "profile_id", "generation",
                    "manifest_fp", "linked_at"),
        "foreign_keys": ((("account",), "kg_account", ("account",)),),
        "unique": (("account_id",),),
    },
    "kg_garden_anchor": {
        "primary_key": ("anchor_id",),
        "columns": ("anchor_id", "generation", "manifest_fp",
                    "instance_uuid", "db_name", "links_fp", "created_at"),
        "foreign_keys": (),
        "unique": (),
    },
}


GARDEN_TABLE_KEYS = {
    "kg_person": ("teacher",), "kg_device": ("device",),
    "kg_browser": ("device",), "kg_challenge": ("nonce_hash",),
    "kg_scope": ("slot",), "kg_session": ("token_hash",),
    "kg_version": ("plan_id", "version"), "kg_reserve": ("teacher",),
    "kg_class": ("site", "kindergarten", "class_id"),
    "kg_admin": ("admin_id",), "kg_admin_session": ("token_hash",),
    "kg_account": ("account",), "kg_membership": ("account",),
    "kg_audit": ("id",), "kg_term": ("term_id",),
    "kg_offline_record": ("record_id", "version"),
    "kg_offline_attachment": ("attachment_id",),
    "kg_object": ("object_id",), "kg_shared_item": ("item_id",),
    "kg_inspector": ("inspector_id",),
    "kg_inspector_session": ("token_hash",),
    "kg_inspector_grant": ("inspector_id", "teacher", "kind"),
    "kg_submission": ("submission_id",),
    "kg_action_receipt": ("request_id",),
    "kg_personal_epoch": ("teacher",),
    "kg_personal_plan": ("plan_id",),
    "kg_personal_version": ("plan_id", "version"),
    "kg_personal_change": ("position",),
    "kg_personal_op": ("teacher", "op_no"),
}
GARDEN_ALL_KEYS = dict(GARDEN_TABLE_KEYS)
for _name, _spec in GARDEN_EXTENSION_EXPECTED.items():
    GARDEN_ALL_KEYS[_name] = _spec["primary_key"]


GARDEN_COLUMNS = {
    "kg_person": ("teacher", "site", "kindergarten", "class_id",
                  "profile_id", "editor_generation", "work_day", "verifier",
                  "active", "plan_id", "head"),
    "kg_device": ("device", "proof", "pairing", "active", "generation"),
    "kg_browser": ("device", "key_id"),
    "kg_challenge": ("nonce_hash", "context_hash", "deadline"),
    "kg_scope": ("slot", "teacher", "device", "binding", "key_version",
                 "rotation"),
    "kg_session": ("token_hash", "slot", "generation", "expires_at",
                   "revoked"),
    "kg_version": ("plan_id", "version", "baseline", "op_no", "content_fp",
                   "body"),
    "kg_reserve": ("teacher", "site", "kindergarten", "reserved_at"),
    "kg_class": ("site", "kindergarten", "class_id", "name"),
    "kg_admin": ("admin_id", "site", "kindergarten", "verifier"),
    "kg_admin_session": ("token_hash", "admin_id", "expires_at", "revoked"),
    "kg_account": ("account", "account_id", "site", "kindergarten",
                   "display_name", "verifier", "status", "teacher",
                   "audit_at", "audit_admin", "created_at"),
    "kg_membership": ("account", "teacher", "site", "kindergarten",
                      "class_id", "selected_at"),
    "kg_audit": ("id", "subject", "action", "admin", "at", "detail"),
    "kg_term": ("term_id", "site", "kindergarten", "name", "calendar",
                "is_current"),
    "kg_offline_record": ("record_id", "version", "teacher", "term_id",
                          "content_fp", "size", "body"),
}
GARDEN_COLUMNS.update({
    "kg_offline_attachment": ("attachment_id", "teacher", "term_id",
                              "record_id", "version", "mime", "size",
                              "sha256", "available", "data"),
    "kg_object": ("object_id", "teacher", "kind", "version", "content_fp",
                  "size", "body"),
    "kg_shared_item": ("item_id", "site", "kindergarten", "class_id",
                       "teacher", "version", "content_fp", "size", "body"),
    "kg_inspector": ("inspector_id", "site", "kindergarten", "verifier",
                     "active"),
    "kg_inspector_session": ("token_hash", "inspector_id", "expires_at",
                             "revoked"),
    "kg_inspector_grant": ("inspector_id", "teacher", "kind"),
    "kg_submission": ("submission_id", "teacher", "kind", "version",
                      "content_fp", "size", "body", "submitted_at"),
    "kg_action_receipt": ("request_id", "action", "subject", "scope",
                          "content_fp", "authorized", "completed", "detail",
                          "at"),
    "kg_personal_epoch": ("teacher", "epoch", "hmac_key", "updated_at"),
    "kg_personal_plan": ("plan_id", "teacher", "site", "kindergarten",
                         "profile_id", "class_id", "editor_generation",
                         "plan_date", "head", "deleted", "is_work_day",
                         "created_at"),
    "kg_personal_version": ("plan_id", "version", "baseline", "op_no",
                            "content_fp", "size", "body", "deleted",
                            "created_at"),
    "kg_personal_change": ("position", "plan_id", "teacher", "plan_date",
                           "version", "baseline", "op_no", "content_fp",
                           "size", "kind", "created_at"),
    "kg_personal_op": ("teacher", "op_no", "plan_id", "plan_date", "kind",
                       "origin", "baseline", "result_version", "content_fp",
                       "position", "created_at"),
    "kg_garden_link": GARDEN_EXTENSION_EXPECTED["kg_garden_link"]["columns"],
    "kg_garden_anchor": GARDEN_EXTENSION_EXPECTED["kg_garden_anchor"]["columns"],
})


def _pk_map(conn, db) -> dict:
    rows = conn.execute(text(
        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema."
        "key_column_usage WHERE TABLE_SCHEMA = :d "
        "AND CONSTRAINT_NAME = 'PRIMARY' "
        "ORDER BY TABLE_NAME, ORDINAL_POSITION"), {"d": db}).all()
    grouped: dict = {}
    for table, column in rows:
        grouped.setdefault(table, []).append(column)
    return grouped


def _column_sets(conn, db) -> dict:
    rows = conn.execute(text(
        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.columns "
        "WHERE TABLE_SCHEMA = :d"), {"d": db}).all()
    grouped: dict = {}
    for table, column in rows:
        grouped.setdefault(table, set()).add(column)
    return grouped


def _table_names(conn, db) -> set:
    rows = conn.execute(text(
        "SELECT TABLE_NAME FROM information_schema.tables "
        "WHERE TABLE_SCHEMA = :d AND TABLE_TYPE = 'BASE TABLE'"),
        {"d": db}).all()
    return {row[0] for row in rows}


def _fk_map(conn, db) -> dict:
    rows = conn.execute(text(
        "SELECT kcu.TABLE_NAME, kcu.CONSTRAINT_NAME, kcu.COLUMN_NAME, "
        "kcu.REFERENCED_TABLE_NAME, kcu.REFERENCED_COLUMN_NAME "
        "FROM information_schema.key_column_usage kcu "
        "WHERE kcu.TABLE_SCHEMA = :d AND kcu.REFERENCED_TABLE_NAME IS NOT NULL "
        "ORDER BY kcu.TABLE_NAME, kcu.CONSTRAINT_NAME, kcu.ORDINAL_POSITION"),
        {"d": db}).all()
    grouped: dict = {}
    for table, name, column, ref_table, ref_column in rows:
        entry = grouped.setdefault(
            (table, name),
            {"table": table, "name": name, "columns": [],
             "ref_table": ref_table, "ref_columns": []})
        entry["columns"].append(column)
        entry["ref_columns"].append(ref_column)
    result: dict = {}
    for entry in grouped.values():
        result.setdefault(entry["table"], []).append(entry)
    return result


def _unique_map(conn, db) -> dict:
    rows = conn.execute(text(
        "SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME FROM "
        "information_schema.statistics WHERE TABLE_SCHEMA = :d "
        "AND NON_UNIQUE = 0 AND INDEX_NAME <> 'PRIMARY' "
        "ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX"), {"d": db}).all()
    grouped: dict = {}
    for table, name, column in rows:
        grouped.setdefault((table, name), []).append(column)
    result: dict = {}
    for (table, _name), columns in grouped.items():
        result.setdefault(table, set()).add(tuple(columns))
    return result


def _has_fk(fks, table, cols, ref_table, ref_cols):
    return any(entry["columns"] == list(cols)
               and entry["ref_table"] == ref_table
               and entry["ref_columns"] == list(ref_cols)
               for entry in fks.get(table, []))


def inspect_garden_schema(conn, *, db) -> dict:
    """Exact table set, exact column sets, primary keys and required
    constraints of kindergarten 0001..0005 in the explicit database."""
    names = _table_names(conn, db)
    if names != set(GARDEN_COLUMNS):
        raise unavailable("园所表集合与预期不一致")
    pks = _pk_map(conn, db)
    for table, key in GARDEN_ALL_KEYS.items():
        if tuple(pks.get(table, ())) != tuple(key):
            raise unavailable("园所表主键与预期不一致")
    cols = _column_sets(conn, db)
    for table, expected in GARDEN_COLUMNS.items():
        if cols.get(table, set()) != set(expected):
            raise unavailable("园所表列集合与预期不一致")
    fks = _fk_map(conn, db)
    uniques = _unique_map(conn, db)
    for table, spec in GARDEN_EXTENSION_EXPECTED.items():
        for cols_spec, ref_table, ref_cols in spec["foreign_keys"]:
            if not _has_fk(fks, table, cols_spec, ref_table, ref_cols):
                raise unavailable("园所扩展表约束不一致")
        for cols_spec in spec["unique"]:
            if tuple(cols_spec) not in uniques.get(table, set()):
                raise unavailable("园所扩展表约束不一致")
    return {"tables": len(GARDEN_COLUMNS)}


def _collab_snapshot(conn, db, *, header_expect=None):
    """Normalized collaboration snapshot of an EXPLICIT database, matching
    the frozen collaboration.schema structure exactly."""
    tables_rows = conn.execute(text(
        "SELECT TABLE_NAME, ENGINE FROM information_schema.tables "
        "WHERE TABLE_SCHEMA = :d AND TABLE_TYPE = 'BASE TABLE' "
        "ORDER BY TABLE_NAME"), {"d": db}).all()
    violations = []
    views = conn.execute(text(
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE TABLE_SCHEMA = :d AND TABLE_TYPE = 'VIEW'"), {"d": db}).scalar()
    if views:
        violations.append({"kind": "views", "count": int(views)})
    tables = {row[0]: {"columns": [], "primary_key": [], "foreign_keys": [],
                       "indexes": []} for row in tables_rows}
    for row in tables_rows:
        if row[1] != "InnoDB":
            violations.append({"kind": "engine", "table": row[0],
                               "value": row[1]})
    column_rows = conn.execute(text(
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, "
        "COLUMN_DEFAULT, EXTRA, CHARACTER_SET_NAME, COLLATION_NAME "
        "FROM information_schema.columns WHERE TABLE_SCHEMA = :d "
        "ORDER BY TABLE_NAME, ORDINAL_POSITION"), {"d": db}).all()
    for row in column_rows:
        if row[0] in tables:
            tables[row[0]]["columns"].append({
                "name": row[1], "type": row[2], "nullable": row[3] == "YES",
                "default": row[4], "extra": row[5], "charset": row[6],
                "collation": row[7]})
    pk_rows = conn.execute(text(
        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema."
        "key_column_usage WHERE TABLE_SCHEMA = :d "
        "AND CONSTRAINT_NAME = 'PRIMARY' "
        "ORDER BY TABLE_NAME, ORDINAL_POSITION"), {"d": db}).all()
    for row in pk_rows:
        if row[0] in tables:
            tables[row[0]]["primary_key"].append(row[1])
    fk_rows = conn.execute(text(
        "SELECT kcu.TABLE_NAME, kcu.CONSTRAINT_NAME, kcu.COLUMN_NAME, "
        "kcu.REFERENCED_TABLE_NAME, kcu.REFERENCED_COLUMN_NAME, "
        "rc.UPDATE_RULE, rc.DELETE_RULE, kcu.REFERENCED_TABLE_SCHEMA "
        "FROM information_schema.key_column_usage kcu "
        "JOIN information_schema.referential_constraints rc ON "
        "kcu.CONSTRAINT_SCHEMA=rc.CONSTRAINT_SCHEMA AND "
        "kcu.CONSTRAINT_NAME=rc.CONSTRAINT_NAME AND "
        "kcu.TABLE_NAME=rc.TABLE_NAME "
        "WHERE kcu.CONSTRAINT_SCHEMA = :d AND "
        "kcu.REFERENCED_TABLE_NAME IS NOT NULL "
        "ORDER BY kcu.TABLE_NAME, kcu.CONSTRAINT_NAME, kcu.ORDINAL_POSITION"),
        {"d": db}).all()
    grouped: dict = {}
    for row in fk_rows:
        if row[7] != db:
            violations.append({"kind": "cross_db_fk", "table": row[0],
                               "name": row[1]})
        entry = grouped.setdefault(
            (row[0], row[1]),
            {"table": row[0], "name": row[1], "columns": [],
             "referenced_table": row[3], "referenced_columns": [],
             "on_update": row[5], "on_delete": row[6]})
        entry["columns"].append(row[2])
        entry["referenced_columns"].append(row[4])
    for entry in grouped.values():
        tables[entry["table"]]["foreign_keys"].append(entry)
    idx_rows = conn.execute(text(
        "SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME, NON_UNIQUE, INDEX_TYPE, "
        "SUB_PART FROM information_schema.statistics WHERE TABLE_SCHEMA = :d "
        "ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX"), {"d": db}).all()
    grouped_idx: dict = {}
    prefix_seen = False
    for row in idx_rows:
        if row[5] is not None and not prefix_seen:
            violations.append({"kind": "prefix_index", "table": row[0],
                               "name": row[1]})
            prefix_seen = True
        entry = grouped_idx.setdefault(
            (row[0], row[1]),
            {"name": row[1], "columns": [], "unique": not bool(int(row[3])),
             "type": row[4]})
        entry["columns"].append(row[2])
    for (table_name, _), entry in grouped_idx.items():
        tables[table_name]["indexes"].append(entry)
    header_name = "collaboration_schema_migrations"
    header_present = header_name in tables
    header_rows: list = []
    if header_present:
        names = [column["name"] for column in tables[header_name]["columns"]]
        raw = conn.execute(text(
            "SELECT * FROM " + _qt(db, header_name) + " LIMIT 2")).all()
        header_rows = [dict(zip(names, row)) for row in raw]
    return {"db_name": header_expect or db, "tables": tables,
            "header": {"present": header_present, "rows": header_rows},
            "violations": violations}


def _check_snapshot_tables(tables, expected) -> None:
    for table, spec in expected.items():
        info = tables.get(table)
        if info is None:
            raise unavailable("隔离保护表结构校验失败")
        if tuple(info["primary_key"]) != tuple(spec["primary_key"]):
            raise unavailable("隔离保护表主键校验失败")
        names = {column["name"] for column in info["columns"]}
        if names != set(spec["columns"]):
            raise unavailable("隔离保护表列集合校验失败")
        for cols_spec, ref_table, ref_cols in spec["foreign_keys"]:
            matched = any(
                fk["columns"] == list(cols_spec)
                and fk["referenced_table"] == ref_table
                and fk["referenced_columns"] == list(ref_cols)
                for fk in info["foreign_keys"])
            if not matched:
                raise unavailable("隔离保护表约束校验失败")
        for cols_spec in spec["unique"]:
            matched = any(
                index.get("unique")
                and tuple(index["columns"]) == tuple(cols_spec)
                and index["name"] != "PRIMARY"
                for index in info["indexes"])
            if not matched:
                raise unavailable("隔离保护表约束校验失败")


def _orphans_in_db(conn, db, version) -> bool:
    from ..collaboration.schema import _expected_table_set, _load_manifest
    expected = _expected_table_set(_load_manifest(), version)
    for _table_name, table in expected.items():
        for fk in table["foreign_keys"]:
            child = fk["table"]
            parent = fk["referenced_table"]
            columns = fk["columns"]
            parents = fk["referenced_columns"]
            join = " AND ".join("c.`%s` = p.`%s`" % (c, p)
                                for c, p in zip(columns, parents))
            where = " AND ".join("c.`%s` IS NOT NULL" % c for c in columns)
            sql = ("SELECT 1 FROM " + _qt(db, child) + " c LEFT JOIN "
                   + _qt(db, parent) + " p ON " + join + " WHERE " + where
                   + " AND p.`" + parents[0] + "` IS NULL LIMIT 1")
            if conn.execute(text(sql)).first() is not None:
                return True
    return False


def inspect_collaboration_extended(conn, *, db, expect_header_db_name=None):
    """Strict 0015 on the remainder plus the approved extension, scanned in
    the explicit ``db`` (qualified) so it never relies on ``DATABASE()``."""
    from ..collaboration.schema import (SchemaState,
                                        classify_collaboration_schema)
    expect = expect_header_db_name or db
    snapshot = _collab_snapshot(conn, db, header_expect=expect)
    extension = {}
    for table in COLLAB_EXTENSION_EXPECTED:
        if table not in snapshot["tables"]:
            raise unavailable("协作扩展表缺失")
        extension[table] = snapshot["tables"].pop(table)
    _check_snapshot_tables(extension, COLLAB_EXTENSION_EXPECTED)
    state = classify_collaboration_schema(snapshot)
    if state.name != "current_0015":
        raise unavailable("协作库 0015 结构未通过联合扫描")
    if _orphans_in_db(conn, db, 15):
        raise unavailable("协作库存在孤儿行")
    return SchemaState("current_0015", 15)
