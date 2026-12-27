"""Physical anchors, link rows and strict paired verification for P3 close.

Collaboration database: ``garden_links`` (0016 marker rows) plus the 0017
``garden_anchor`` row.  Kindergarten database: ``kg_garden_link`` rows plus
the 0005 ``kg_garden_anchor`` row.  Every function reads or writes through
one cross-database connection on the shared MySQL 8.4 instance and raises
:class:`AnchorError` with sanitized messages only.  Nothing here is
reachable over HTTP.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

from sqlalchemy import text

COLLAB_LINK_TABLE = "garden_links"
COLLAB_ANCHOR_TABLE = "garden_anchor"
GARDEN_LINK_TABLE = "kg_garden_link"
GARDEN_ANCHOR_TABLE = "kg_garden_anchor"
_ANCHOR_IDS = {"collab": "collab", "kindergarten": "kindergarten"}
_HEX32 = re.compile(r"[0-9a-f]{32}")


class AnchorError(Exception):
    """Sanitized protection failure shared by both service sides."""

    def __init__(self, status_code, code, message):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def unavailable(message="关联保护暂不可用"):
    return AnchorError(503, "GARDEN_PROTECTION_UNAVAILABLE", message)


def generation_mismatch(message="关联保护代次不一致"):
    return AnchorError(409, "GARDEN_GENERATION_MISMATCH", message)


def _hex32(value) -> str:
    if hasattr(value, "hex"):
        return value.hex
    return str(value).replace("-", "").lower()


def _qt(db, table) -> str:
    return f"`{db}`.`{table}`"


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def links_fingerprint(rows) -> str:
    canonical = [
        {key: row[key]
         for key in ("teacher_ref", "account", "site", "kindergarten")}
        for row in sorted(rows, key=lambda item: item["teacher_ref"])
    ]
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


EMPTY_LINKS_FP = links_fingerprint([])


def _link_map(rows) -> dict:
    return {row["teacher_ref"]: (row["site"], row["kindergarten"],
                                 row["account"]) for row in rows}


def read_collab_links(conn, db, *, lock=False) -> list:
    suffix = " FOR UPDATE" if lock else ""
    rows = conn.execute(text(
        "SELECT teacher_id, site, kindergarten, account FROM "
        + _qt(db, COLLAB_LINK_TABLE) + " ORDER BY teacher_id"
        + suffix)).mappings().all()
    return [dict(row, teacher_ref=row["teacher_id"]) for row in rows]


def read_garden_links(conn, db, *, lock=False) -> list:
    suffix = " FOR UPDATE" if lock else ""
    rows = conn.execute(text(
        "SELECT teacher_ref, account, site, kindergarten, account_id, "
        "teacher, profile_id, generation, manifest_fp FROM "
        + _qt(db, GARDEN_LINK_TABLE) + " ORDER BY teacher_ref"
        + suffix)).mappings().all()
    return [dict(row) for row in rows]


def read_anchor(conn, *, db, table, anchor_id, lock=False) -> dict | None:
    suffix = " FOR UPDATE" if lock else ""
    row = conn.execute(text(
        "SELECT anchor_id, generation, manifest_fp, instance_uuid, db_name, "
        "links_fp FROM " + _qt(db, table) + " WHERE anchor_id = :a"
        + suffix), {"a": anchor_id}).mappings().first()
    return dict(row) if row is not None else None


def _anchor_targets(manifest):
    return (
        (manifest["collab_database"], COLLAB_ANCHOR_TABLE, "collab"),
        (manifest["kindergarten_database"], GARDEN_ANCHOR_TABLE,
         "kindergarten"),
    )


def write_anchor(conn, side, *, manifest, fp, db_name, links_fp) -> str:
    """Trusted one-time anchor write; an existing mismatched row refuses."""
    table = COLLAB_ANCHOR_TABLE if side == "collab" else GARDEN_ANCHOR_TABLE
    anchor_id = _ANCHOR_IDS[side]
    existing = read_anchor(conn, db=db_name, table=table, anchor_id=anchor_id)
    if existing is None:
        conn.execute(text(
            "INSERT INTO " + _qt(db_name, table) +
            " (anchor_id, generation, manifest_fp, instance_uuid, db_name, "
            "links_fp, created_at) VALUES (:a,:g,:f,:u,:d,:l,:at)"),
            {"a": anchor_id, "g": manifest["generation"], "f": fp,
             "u": manifest["instance_uuid"], "d": db_name, "l": links_fp,
             "at": time.time_ns() // 1_000_000})
        return "created"
    if (existing["generation"] == manifest["generation"]
            and existing["manifest_fp"] == fp
            and existing["instance_uuid"] == manifest["instance_uuid"]
            and existing["db_name"] == db_name
            and existing["links_fp"] == links_fp):
        return "unchanged"
    raise generation_mismatch("锚点已存在且与配置不一致")


def update_links_fp(conn, *, manifest, fp) -> str:
    """Lock the current link rows, recompute the fingerprint over the exact
    full-row mapping and sign both anchors in one transaction."""
    collab_rows = read_collab_links(conn, manifest["collab_database"],
                                    lock=True)
    garden_rows = read_garden_links(conn, manifest["kindergarten_database"],
                                    lock=True)
    if _link_map(collab_rows) != _link_map(garden_rows):
        raise unavailable("两库关联明细不一致")
    new_fp = links_fingerprint(garden_rows)
    for db, table, anchor_id in _anchor_targets(manifest):
        result = conn.execute(text(
            "UPDATE " + _qt(db, table) +
            " SET links_fp = :l WHERE anchor_id = :a AND generation = :g "
            "AND manifest_fp = :f"),
            {"l": new_fp, "a": anchor_id, "g": manifest["generation"],
             "f": fp})
        if (result.rowcount or 0) != 1:
            raise unavailable("锚点签名更新失败")
    return new_fp


def check_pair(conn, *, manifest, fp, read_collab_db=None,
               read_garden_db=None, header_db_name=None) -> dict:
    """Verify the instance, both anchor rows, the 0015 header name and both
    link sets on ONE cross-database connection (Connection or Session).
    ``read_*`` pin the actual databases scanned while the stored anchor
    names stay the manifest's names (used by the restore rebind)."""
    c_db = manifest["collab_database"]
    g_db = manifest["kindergarten_database"]
    c_read = read_collab_db or c_db
    g_read = read_garden_db or g_db
    expect_header = header_db_name or c_db
    instance = conn.execute(text("SELECT @@server_uuid")).scalar()
    if instance != manifest["instance_uuid"]:
        raise unavailable("关联保护实例不匹配")
    for db, tables in ((c_read, (COLLAB_LINK_TABLE, COLLAB_ANCHOR_TABLE)),
                       (g_read, (GARDEN_LINK_TABLE, GARDEN_ANCHOR_TABLE))):
        for table in tables:
            found = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = :d AND table_name = :t "
                "AND table_type = 'BASE TABLE'"),
                {"d": db, "t": table}).scalar()
            if not found:
                raise unavailable("关联保护扩展表缺失")
    header = conn.execute(text(
        "SELECT version, db_name FROM "
        + _qt(c_read, "collaboration_schema_migrations")
        + " LIMIT 2")).all()
    if (len(header) != 1 or int(header[0][0]) != 15
            or header[0][1] != expect_header):
        raise unavailable("协作库版本头校验失败")
    anchor_c = read_anchor(conn, db=c_read, table=COLLAB_ANCHOR_TABLE,
                           anchor_id="collab")
    anchor_g = read_anchor(conn, db=g_read, table=GARDEN_ANCHOR_TABLE,
                           anchor_id="kindergarten")
    for anchor, side_db in ((anchor_c, c_db), (anchor_g, g_db)):
        if anchor is None:
            raise unavailable("关联保护锚点缺失")
        if (anchor["generation"] != manifest["generation"]
                or anchor["manifest_fp"] != fp):
            raise generation_mismatch()
        if (anchor["instance_uuid"] != manifest["instance_uuid"]
                or anchor["db_name"] != side_db):
            raise unavailable("关联保护锚点与配置不一致")
    collab_rows = read_collab_links(conn, c_read)
    garden_rows = read_garden_links(conn, g_read)
    if _link_map(collab_rows) != _link_map(garden_rows):
        raise unavailable("两库关联明细不一致")
    fp_now = links_fingerprint(garden_rows)
    if anchor_c["links_fp"] != fp_now or anchor_g["links_fp"] != fp_now:
        raise unavailable("关联保护进度摘要不一致")
    for row in garden_rows:
        _verify_link_row(conn, manifest, fp, row, c_read, g_read)
    linked = {row["teacher_ref"] for row in garden_rows}
    for mapping in manifest["mappings"]:
        if mapping["teacher_id"] in linked:
            continue
        epoch = conn.execute(text(
            "SELECT 1 FROM " + _qt(g_read, "kg_personal_epoch")
            + " WHERE teacher = :t"),
            {"t": mapping["teacher"]}).first()
        if epoch is not None:
            raise unavailable("关联明细与个人开通不一致")
    return {"generation": manifest["generation"], "links": len(garden_rows)}


def _verify_link_row(conn, manifest, fp, row, c_db, g_db,
                     *, check_marks=True) -> None:
    from .manifest import mapping_for
    mapping = mapping_for(manifest, teacher_ref=row["teacher_ref"])
    if (mapping is None or mapping["account"] != row["account"]
            or mapping["site"] != row["site"]
            or mapping["kindergarten"] != row["kindergarten"]
            or mapping["teacher"] != row["teacher"]
            or mapping["profile_id"] != row["profile_id"]):
        raise unavailable("关联明细与受控配置不一致")
    if check_marks and (row.get("generation") != manifest["generation"]
                        or row.get("manifest_fp") != fp):
        raise unavailable("关联明细代次标记不一致")
    teacher = conn.execute(text(
        "SELECT id, school_id, deleted_at FROM " + _qt(c_db, "teachers")
        + " WHERE id = :t"), {"t": row["teacher_ref"]}).first()
    if (teacher is None or teacher[2] is not None
            or _hex32(teacher[1]) != manifest["school_id"]):
        raise unavailable("关联的协作教师不存在")
    account = conn.execute(text(
        "SELECT account_id, site, kindergarten, status, teacher FROM "
        + _qt(g_db, "kg_account") + " WHERE account = :a"),
        {"a": row["account"]}).mappings().first()
    if (account is None
            or _hex32(account["account_id"]) != _hex32(row["account_id"])
            or account["site"] != mapping["site"]
            or account["kindergarten"] != mapping["kindergarten"]
            or account["teacher"] != mapping["teacher"]
            or account["status"] not in ("active", "disabled")):
        raise unavailable("关联的园所账号不一致")
    person = conn.execute(text(
        "SELECT site, kindergarten, profile_id, active, plan_id, head, "
        "work_day, editor_generation, class_id FROM "
        + _qt(g_db, "kg_person") + " WHERE teacher = :t"),
        {"t": mapping["teacher"]}).mappings().first()
    if (person is None or not int(person["active"])
            or person["site"] != mapping["site"]
            or person["kindergarten"] != mapping["kindergarten"]
            or person["profile_id"] != mapping["profile_id"]):
        raise unavailable("关联的园所档案不一致")
    plan = conn.execute(text(
        "SELECT * FROM " + _qt(g_db, "kg_personal_plan")
        + " WHERE plan_id = :p AND teacher = :t AND is_work_day = 1"),
        {"p": person["plan_id"], "t": mapping["teacher"]}).mappings().first()
    if (plan is None or int(plan["deleted"]) != 0
            or plan["plan_date"] != person["work_day"]
            or int(plan["head"]) != int(person["head"])
            or plan["site"] != person["site"]
            or plan["kindergarten"] != person["kindergarten"]
            or plan["profile_id"] != person["profile_id"]
            or int(plan["editor_generation"]) != int(person["editor_generation"])
            or plan["class_id"] != person["class_id"]):
        raise unavailable("关联的原工作日头不一致")
    head = conn.execute(text(
        "SELECT body, content_fp FROM " + _qt(g_db, "kg_version")
        + " WHERE plan_id = :p AND version = :v"),
        {"p": person["plan_id"], "v": int(person["head"])}).mappings().first()
    if head is None or _sha256(head["body"]) != head["content_fp"]:
        raise unavailable("关联的原工作日头不一致")
    epoch = conn.execute(text(
        "SELECT 1 FROM " + _qt(g_db, "kg_personal_epoch")
        + " WHERE teacher = :t"), {"t": mapping["teacher"]}).first()
    if epoch is None:
        raise unavailable("关联的个人开通缺失")


def rebind_anchor_pair(conn, *, manifest, fp, previous_manifest, previous_fp,
                       read_collab_db, read_garden_db) -> str:
    """Trusted explicit restore/rotation command (never automatic, no HTTP).

    First verifies the restored databases strictly against the PREVIOUS
    private manifest (both anchors, instance, link rows, original marks
    generation/manifest_fp, original db names and the 0015 header db_name),
    then verifies the same links against the NEW manifest, and finally in
    this same transaction rewrites both anchors, the kg_garden_link marks
    and the 0015 header db_name.  Any inconsistency refuses without a write.
    """
    if previous_manifest["instance_uuid"] != manifest["instance_uuid"]:
        raise unavailable("实例与恢复目标不一致，拒绝重新绑定")
    check_pair(conn, manifest=previous_manifest, fp=previous_fp,
               read_collab_db=read_collab_db, read_garden_db=read_garden_db,
               header_db_name=previous_manifest["collab_database"])
    rows = read_garden_links(conn, read_garden_db, lock=True)
    for row in rows:
        _verify_link_row(conn, manifest, fp, row, read_collab_db,
                         read_garden_db, check_marks=False)
    new_links_fp = links_fingerprint(rows)
    now_ms = time.time_ns() // 1_000_000
    for db, table, anchor_id, side_db in (
            (read_collab_db, COLLAB_ANCHOR_TABLE, "collab",
             manifest["collab_database"]),
            (read_garden_db, GARDEN_ANCHOR_TABLE, "kindergarten",
             manifest["kindergarten_database"])):
        if read_anchor(conn, db=db, table=table, anchor_id=anchor_id,
                       lock=True) is None:
            raise unavailable("锚点缺失，无法重新绑定")
        conn.execute(text(
            "UPDATE " + _qt(db, table) +
            " SET generation = :ng, manifest_fp = :nf, instance_uuid = :u, "
            "db_name = :d, links_fp = :l, created_at = :at "
            "WHERE anchor_id = :a"),
            {"ng": manifest["generation"], "nf": fp,
             "u": manifest["instance_uuid"], "d": side_db,
             "l": new_links_fp, "at": now_ms, "a": anchor_id})
    conn.execute(text(
        "UPDATE " + _qt(read_garden_db, GARDEN_LINK_TABLE) +
        " SET generation = :ng, manifest_fp = :nf "
        "WHERE generation = :pg AND manifest_fp = :pf"),
        {"ng": manifest["generation"], "nf": fp,
         "pg": previous_manifest["generation"], "pf": previous_fp})
    conn.execute(text(
        "UPDATE " + _qt(read_collab_db, "collaboration_schema_migrations")
        + " SET db_name = :new WHERE version = 15 AND db_name = :old"),
        {"new": manifest["collab_database"],
         "old": previous_manifest["collab_database"]})
    check_pair(conn, manifest=manifest, fp=fp,
               read_collab_db=read_collab_db, read_garden_db=read_garden_db)
    return new_links_fp
