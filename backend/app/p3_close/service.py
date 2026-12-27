"""Explicit P3-close joint assembly, trusted commands and runtime guard.

Trusted operator commands (synthetic isolated databases only)::

    service.install_collab_schema(engine_c)   # 0015+header, 0016, 0017
    service.install_garden_schema(engine_g)   # 0001..0004, 0005
    with engine_c.begin() as conn:
        service.ensure_anchor(conn, "collab", manifest_path=path)
    with engine_g.begin() as conn:
        service.ensure_anchor(conn, "kindergarten", manifest_path=path)

Controlled association plus personal opening, one cross-database
transaction on the garden connection (rolls back without orphans)::

    with engine_g.begin() as conn:
        service.build_protection(path).bind_and_open(
            conn, teacher_ref="<32hex>", account="<account>")

Cold recovery after a full two-database restore: restore both dedicated
databases from the same backup, point the manifest at the target, verify
both link sets and every referenced identity, then rebind once::

    old_path = "<previous private manifest file>"
    new_path = "<new target private manifest file>"
    with engine_g.begin() as conn:
        service.build_protection(new_path).rebind(
            conn, previous_manifest_path=old_path)

No HTTP route opens, links or clears an association, and no runtime check
ever reads a client-supplied field.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from ..collaboration.errors import CollaborationError
from ..collaboration.schema import SchemaState
from .anchor import (AnchorError, COLLAB_ANCHOR_TABLE, COLLAB_LINK_TABLE,
                     GARDEN_ANCHOR_TABLE, GARDEN_LINK_TABLE, _hex32, _qt,
                     check_pair, links_fingerprint, read_collab_links,
                     read_garden_links, rebind_anchor_pair, update_links_fp,
                     unavailable, write_anchor)
from .manifest import (load_manifest, manifest_fingerprint,
                       manifest_path_value, mapping_for)
from .schema import inspect_collaboration_extended, inspect_garden_schema

GARDEN_URL_ENV = "KGM_GARDEN_DATABASE_URL"
GARDEN_ROOT_ENV = "KGM_GARDEN_PRIVATE_ROOT"
GARDEN_ORIGIN_ENV = "KGM_GARDEN_ORIGIN"
GARDEN_VERIFY_INTERVAL_ENV = "KGM_GARDEN_VERIFY_INTERVAL_MS"

_HERE = Path(__file__).resolve().parents[2]
_KG_MYSQL = _HERE / "migrations_kindergarten" / "mysql"
_KG_ISOLATED = _HERE / "migrations_kindergarten" / "isolated"
_COLLAB_ISOLATED = _HERE / "migrations_collaboration" / "isolated"


def _apply(conn, path: Path) -> None:
    from ..collaboration.legacy import _statements as split_statements
    for statement in split_statements(path.read_text(encoding="utf-8-sig")):
        conn.exec_driver_sql(statement)


def install_collab_schema(engine, *, with_header: bool = True) -> dict:
    """Explicit installer: frozen 0015 chain with header, then 0016+0017."""
    from ..collaboration.legacy import install_collaboration
    install_collaboration(engine, with_header=with_header)
    with engine.begin() as conn:
        _apply(conn, _COLLAB_ISOLATED / "0016_garden_link.sql")
        _apply(conn, _COLLAB_ISOLATED / "0017_garden_anchor.sql")
    with engine.connect() as conn:
        db = conn.exec_driver_sql("SELECT DATABASE()").scalar()
        inspect_collaboration_extended(conn, db=db,
                                       expect_header_db_name=db)
    return {"ok": True, "side": "collab"}


def install_garden_schema(engine) -> dict:
    """Explicit installer for kindergarten 0001..0004 plus isolated 0005."""
    with engine.connect() as conn:
        if conn.exec_driver_sql("SHOW TABLES").all():
            raise AnchorError(409, "GARDEN_INSTALL_REFUSED",
                              "园所目标不是零表空库")
    with engine.begin() as conn:
        for name in ("0001_initial.sql", "0002_kindergarten_identity.sql",
                     "0003_offline.sql", "0004_online_records.sql"):
            _apply(conn, _KG_MYSQL / name)
        _apply(conn, _KG_ISOLATED / "0005_garden_protection.sql")
    with engine.connect() as conn:
        db = conn.exec_driver_sql("SELECT DATABASE()").scalar()
        inspect_garden_schema(conn, db=db)
    return {"ok": True, "side": "kindergarten"}


def build_protection(manifest_path=None):
    resolved = manifest_path_value(manifest_path)
    return GardenProtection(resolved, load_manifest(resolved))


def ensure_anchor(conn, side, *, manifest_path=None, manifest=None) -> str:
    """Trusted one-time anchor row write for ``side`` on its own database.

    The row is signed with the fingerprint of the link rows that already
    exist on this side, so an explicit repair after a lost anchor row stays
    consistent with the surviving peer anchor."""
    if manifest is None:
        manifest = load_manifest(manifest_path)
    db_name = (manifest["collab_database"] if side == "collab"
               else manifest["kindergarten_database"])
    if side == "collab":
        rows = read_collab_links(conn, manifest["collab_database"])
    else:
        rows = read_garden_links(conn, manifest["kindergarten_database"])
    return write_anchor(conn, side, manifest=manifest,
                        fp=manifest_fingerprint(manifest), db_name=db_name,
                        links_fp=links_fingerprint(rows))


class GardenProtection:
    """Server-side trusted protection bound to one private manifest path.

    Every runtime decision reloads the private manifest from its path; a
    missing, changed or unreadable manifest fails closed.
    """

    def __init__(self, manifest_path, manifest=None):
        self.manifest_path = manifest_path_value(manifest_path)
        self.manifest = (manifest if manifest is not None
                         else load_manifest(self.manifest_path))
        self.fingerprint = manifest_fingerprint(self.manifest)
        self.engine = None

    @property
    def mappings(self) -> tuple:
        return tuple(self.manifest["mappings"])

    def _fresh(self):
        try:
            manifest = load_manifest(self.manifest_path)
        except Exception:
            raise AnchorError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                              "受控清单不可用") from None
        fp = manifest_fingerprint(manifest)
        if fp != self.fingerprint:
            raise AnchorError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                              "受控清单与启动配置不一致，需重启")
        return manifest, fp

    def attach(self, engine):
        """Joint startup verification; returns the SchemaState for the log."""
        manifest, fp = self._fresh()
        c_db = manifest["collab_database"]
        g_db = manifest["kindergarten_database"]
        with engine.connect() as conn:
            db = conn.execute(text("SELECT DATABASE()")).scalar()
            if db != c_db:
                raise AnchorError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                                  "协作库名与受控配置不一致")
            inspect_collaboration_extended(conn, db=c_db,
                                           expect_header_db_name=c_db)
            inspect_garden_schema(conn, db=g_db)
            check_pair(conn, manifest=manifest, fp=fp)
        self.manifest = manifest
        self.fingerprint = fp
        self.engine = engine
        return SchemaState("current_0015", 15)

    def verify_garden(self, conn) -> dict:
        """Runtime garden-side fact check on one cross-DB connection."""
        manifest, fp = self._fresh()
        try:
            return check_pair(conn, manifest=manifest, fp=fp)
        except AnchorError:
            raise
        except SQLAlchemyError:
            raise unavailable("关联保护暂不可用") from None

    def guard(self, session, teacher_id) -> None:
        """Runtime old-reset decision inside the reset transaction.

        Unreadable databases/manifests and inconsistent paired state are
        classified as sanitized 503 GARDEN_PROTECTION_UNAVAILABLE; only a
        fully paired linked teacher answers 409 GARDEN_LINKED."""
        try:
            self._guard_inner(session, teacher_id)
        except CollaborationError:
            raise
        except AnchorError as exc:
            raise CollaborationError(exc.status_code, exc.code,
                                     exc.message) from None
        except Exception:
            raise CollaborationError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                                     "关联保护暂不可用") from None

    def _guard_inner(self, session, teacher_id) -> None:
        """Runtime old-reset decision inside the reset transaction."""
        try:
            manifest, fp = self._fresh()
        except AnchorError as exc:
            raise CollaborationError(exc.status_code, exc.code,
                                     exc.message) from None
        teacher_ref = _hex32(teacher_id)
        c_db = manifest["collab_database"]
        g_db = manifest["kindergarten_database"]
        try:
            collab_row = session.execute(text(
                "SELECT site, kindergarten, account FROM "
                + _qt(c_db, COLLAB_LINK_TABLE) +
                " WHERE teacher_id = :t FOR UPDATE"),
                {"t": teacher_ref}).mappings().first()
            garden_row = session.execute(text(
                "SELECT site, kindergarten, account FROM "
                + _qt(g_db, GARDEN_LINK_TABLE) +
                " WHERE teacher_ref = :t FOR UPDATE"),
                {"t": teacher_ref}).mappings().first()
            check_pair(session, manifest=manifest, fp=fp)
        except AnchorError as exc:
            raise CollaborationError(exc.status_code, exc.code,
                                     exc.message) from None
        except SQLAlchemyError:
            raise CollaborationError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                                     "关联保护暂不可用") from None
        if collab_row is None and garden_row is None:
            return
        if collab_row is None or garden_row is None:
            raise CollaborationError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                                     "两库关联明细不一致")
        if ((collab_row["site"], collab_row["kindergarten"],
             collab_row["account"]) != (garden_row["site"],
                                        garden_row["kindergarten"],
                                        garden_row["account"])):
            raise CollaborationError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                                     "两库关联明细不一致")
        mapping = mapping_for(manifest, teacher_ref=teacher_ref)
        if mapping is None or mapping["account"] != garden_row["account"]:
            raise CollaborationError(503, "GARDEN_PROTECTION_UNAVAILABLE",
                                     "关联明细与受控配置不一致")
        raise CollaborationError(409, "GARDEN_LINKED",
                                 "该教师已关联园所身份，旧重置不删除")

    def bind_and_open(self, conn, *, teacher_ref, account) -> dict:
        """Trusted controlled association plus personal opening.

        One garden-database connection (current database must be the
        manifest garden database), one transaction: the collaboration
        teacher row is locked first, then both anchor rows are locked in a
        fixed order and the full paired state is re-read; the account must
        be the mapped active approved account of the mapped stable teacher
        (enabled person), a reset-first-wins candidate (teacher gone) is
        refused, and an existing personal epoch without a link is refused.
        Rows, anchor signatures and the personal preset commit together."""
        manifest, fp = self._fresh()
        if manifest["features"]["personal_enabled"] is not True:
            raise AnchorError(409, "PERSONAL_NOT_READY",
                              "个人功能已关停，禁止关联开通")
        instance = conn.execute(text("SELECT @@server_uuid")).scalar()
        if instance != manifest["instance_uuid"]:
            raise unavailable("关联保护实例不匹配")
        db = conn.execute(text("SELECT DATABASE()")).scalar()
        c_db = manifest["collab_database"]
        g_db = manifest["kindergarten_database"]
        if db != g_db:
            raise unavailable("园所库名与受控配置不一致")
        teacher_ref = _hex32(teacher_ref)
        mapping = mapping_for(manifest, teacher_ref=teacher_ref)
        if mapping is None or mapping["account"] != account:
            raise AnchorError(404, "GARDEN_MAPPING_MISSING",
                              "没有该稳定身份的受控映射")
        teacher = conn.execute(text(
            "SELECT id, school_id, deleted_at, active FROM "
            + _qt(c_db, "teachers") +
            " WHERE id = :t FOR UPDATE"), {"t": teacher_ref}).first()
        if teacher is None or teacher[2] is not None:
            raise AnchorError(404, "TEACHER_NOT_FOUND", "没有找到该教师")
        if _hex32(teacher[1]) != manifest["school_id"]:
            raise AnchorError(404, "TEACHER_NOT_FOUND", "没有找到该教师")
        if not int(teacher[3]):
            raise AnchorError(409, "TEACHER_INACTIVE", "该教师未在效")
        collab_row = conn.execute(text(
            "SELECT teacher_id FROM " + _qt(c_db, COLLAB_LINK_TABLE) +
            " WHERE teacher_id = :t FOR UPDATE"), {"t": teacher_ref}).first()
        if collab_row is not None:
            raise AnchorError(409, "GARDEN_ALREADY_LINKED",
                              "该教师已关联园所身份")
        for adb, atable, aid in ((c_db, COLLAB_ANCHOR_TABLE, "collab"),
                                 (g_db, GARDEN_ANCHOR_TABLE, "kindergarten")):
            locked = conn.execute(text(
                "SELECT anchor_id FROM " + _qt(adb, atable) +
                " WHERE anchor_id = :a FOR UPDATE"), {"a": aid}).first()
            if locked is None:
                raise unavailable("关联保护锚点缺失")
        check_pair(conn, manifest=manifest, fp=fp)
        account_row = conn.execute(text(
            "SELECT account, account_id, site, kindergarten, status, teacher "
            "FROM kg_account WHERE account = :a FOR UPDATE"),
            {"a": account}).mappings().first()
        if account_row is None:
            raise AnchorError(404, "GARDEN_ACCOUNT_NOT_FOUND",
                              "没有找到该园所账号")
        if account_row["status"] != "active":
            raise AnchorError(409, "GARDEN_ACCOUNT_NOT_ACTIVE",
                              "园所账号未在效")
        if (account_row["site"] != mapping["site"]
                or account_row["kindergarten"] != mapping["kindergarten"]
                or account_row["teacher"] != mapping["teacher"]):
            raise AnchorError(409, "GARDEN_MAPPING_MISMATCH",
                              "园所账号与受控映射不一致")
        person_row = conn.execute(text(
            "SELECT site, kindergarten, profile_id, active, class_id "
            "FROM kg_person WHERE teacher = :t FOR UPDATE"),
            {"t": mapping["teacher"]}).mappings().first()
        if (person_row is None or not int(person_row["active"])
                or person_row["site"] != mapping["site"]
                or person_row["kindergarten"] != mapping["kindergarten"]
                or person_row["profile_id"] != mapping["profile_id"]):
            raise AnchorError(409, "GARDEN_MAPPING_MISMATCH",
                              "园所档案与受控映射不一致")
        membership = conn.execute(text(
            "SELECT account, teacher, site, kindergarten, class_id "
            "FROM kg_membership WHERE account = :a FOR UPDATE"),
            {"a": account}).mappings().first()
        if (membership is None
                or membership["class_id"] != person_row["class_id"]
                or membership["site"] != mapping["site"]
                or membership["kindergarten"] != mapping["kindergarten"]
                or membership["teacher"] != mapping["teacher"]
                or membership["account"] != account):
            raise AnchorError(409, "GARDEN_MAPPING_MISMATCH",
                              "园所选班关系与受控映射不一致")
        epoch = conn.execute(text(
            "SELECT 1 FROM kg_personal_epoch WHERE teacher = :t"),
            {"t": mapping["teacher"]}).first()
        if epoch is not None:
            raise AnchorError(409, "GARDEN_ORPHAN_STATE",
                              "个人开通状态已存在")
        garden_row = conn.execute(text(
            "SELECT teacher_ref FROM "
            + _qt(g_db, GARDEN_LINK_TABLE) +
            " WHERE teacher_ref = :t FOR UPDATE"), {"t": teacher_ref}).first()
        if garden_row is not None:
            raise AnchorError(409, "GARDEN_ALREADY_LINKED",
                              "该教师已关联园所身份")
        return self._commit_link(conn, manifest, fp, mapping, teacher_ref,
                                 account, account_row["account_id"])

    def _commit_link(self, conn, manifest, fp, mapping, teacher_ref, account,
                     account_id) -> dict:
        now_ms = time.time_ns() // 1_000_000
        conn.execute(text(
            "INSERT INTO "
            + _qt(manifest["collab_database"], COLLAB_LINK_TABLE) +
            " (teacher_id, site, kindergarten, account, linked_at) "
            "VALUES (:t,:s,:k,:a,:at)"),
            {"t": teacher_ref, "s": mapping["site"],
             "k": mapping["kindergarten"], "a": account, "at": now_ms})
        conn.execute(text(
            "INSERT INTO "
            + _qt(manifest["kindergarten_database"], GARDEN_LINK_TABLE) +
            " (teacher_ref, account, account_id, site, kindergarten, "
            "teacher, profile_id, generation, manifest_fp, linked_at) "
            "VALUES (:t,:a,:i,:s,:k,:p,:pf,:g,:f,:at)"),
            {"t": teacher_ref, "a": account, "i": _hex32(account_id),
             "s": mapping["site"], "k": mapping["kindergarten"],
             "p": mapping["teacher"], "pf": mapping["profile_id"],
             "g": manifest["generation"], "f": fp, "at": now_ms})
        update_links_fp(conn, manifest=manifest, fp=fp)
        from ..kindergarten.plan_records import provision_personal
        opened = provision_personal(conn, teacher=mapping["teacher"])
        return {"teacher_ref": teacher_ref, "account": account,
                "site": mapping["site"],
                "kindergarten": mapping["kindergarten"],
                "teacher": mapping["teacher"],
                "profile_id": mapping["profile_id"], **opened}

    def rebind(self, conn, *, previous_manifest_path) -> str:
        """Explicit trusted restore/rotation command.

        Verifies the restored databases against the PREVIOUS private
        manifest (anchors, instance, exact link rows, original generation
        and manifest_fp marks, original db names, the 0015 header db_name
        and the full explicit-database structure), then inside the same
        transaction rewrites both anchors, the link-row marks and the 0015
        header for the NEW target, and finally verifies the new state.  Any
        mismatch refuses without a write; never automatic."""
        manifest, fp = self._fresh()
        if not previous_manifest_path:
            raise unavailable("需要原受控清单")
        try:
            previous = load_manifest(previous_manifest_path)
        except Exception:
            raise unavailable("原受控清单不可用") from None
        previous_fp = manifest_fingerprint(previous)
        db = conn.execute(text("SELECT DATABASE()")).scalar()
        c_read = manifest["collab_database"]
        g_read = manifest["kindergarten_database"]
        if db != g_read:
            raise unavailable("园所库名与受控配置不一致")
        inspect_garden_schema(conn, db=g_read)
        inspect_collaboration_extended(
            conn, db=c_read,
            expect_header_db_name=previous["collab_database"])
        new_links_fp = rebind_anchor_pair(
            conn, manifest=manifest, fp=fp, previous_manifest=previous,
            previous_fp=previous_fp, read_collab_db=c_read,
            read_garden_db=g_read)
        inspect_collaboration_extended(conn, db=c_read,
                                       expect_header_db_name=c_read)
        return new_links_fp


class GardenStartError(RuntimeError):
    """Raised when the kindergarten service may not start."""


@dataclass
class GardenService:
    app: Any
    engine: Engine
    state: dict
    private_root: Path | None = None

    def shutdown(self) -> None:
        self.engine.dispose()


def parse_verify_interval_ms(raw):
    """Parse the optional garden verification interval in milliseconds.

    ``None`` (variable absent) keeps the frozen default (ttl_ms) by returning
    ``None``.  Empty, non-numeric, zero and negative values refuse startup;
    errors never echo the supplied value."""
    if raw is None:
        return None
    if type(raw) is not str:
        raise GardenStartError(
            GARDEN_VERIFY_INTERVAL_ENV + " must be a positive integer")
    value = raw.strip()
    if not value or not value.isascii() or not value.isdigit():
        raise GardenStartError(
            GARDEN_VERIFY_INTERVAL_ENV + " must be a positive integer")
    parsed = int(value)
    if parsed <= 0:
        raise GardenStartError(
            GARDEN_VERIFY_INTERVAL_ENV + " must be a positive integer")
    return parsed


def build_garden_service(*, database_url=None, private_root=None,
                         origin=None, manifest_path=None) -> GardenService:
    """Build the protected kindergarten service from explicit values or the
    dedicated ``KGM_GARDEN_*`` env.  The manifest must enable the personal
    feature; a manifest that disables it makes the garden service refuse to
    start while the collaboration side keeps protecting linked teachers."""
    from ..kindergarten.app import create_app
    from ..collaboration.schema import validate_private_root
    from ..collaboration.lifecycle import _wrap_lifespan

    resolved_manifest = manifest_path_value(manifest_path)
    manifest = load_manifest(resolved_manifest)
    fp = manifest_fingerprint(manifest)
    if not manifest["features"]["personal_enabled"]:
        raise GardenStartError(
            "garden service refuses to start with the personal feature disabled")
    verify_interval_ms = parse_verify_interval_ms(
        os.environ.get(GARDEN_VERIFY_INTERVAL_ENV))
    database_url = database_url or os.environ.get(GARDEN_URL_ENV, "").strip()
    if not database_url:
        raise RuntimeError(f"{GARDEN_URL_ENV} is required")
    parsed = make_url(database_url)
    if parsed.drivername != "mysql+pymysql" or parsed.host not in (
            "127.0.0.1", "localhost"):
        raise RuntimeError(
            f"{GARDEN_URL_ENV} must be a loopback mysql+pymysql URL")
    if not parsed.database or parsed.database != manifest["kindergarten_database"]:
        raise RuntimeError(f"{GARDEN_URL_ENV} database must match the manifest")
    private = validate_private_root(
        private_root or os.environ.get(GARDEN_ROOT_ENV, ""))
    key_file = private / "master.key"
    if not key_file.is_file():
        raise RuntimeError("garden master key file missing")
    master = key_file.read_bytes()
    if len(master) != 32:
        raise RuntimeError("garden master key must be exactly 32 bytes")
    origin = origin or os.environ.get(GARDEN_ORIGIN_ENV, "").strip()
    if not origin:
        raise RuntimeError(f"{GARDEN_ORIGIN_ENV} is required")
    engine = create_engine(database_url, hide_parameters=True,
                           pool_pre_ping=True, isolation_level="READ COMMITTED")
    try:
        with engine.connect() as conn:
            db = conn.exec_driver_sql("SELECT DATABASE()").scalar()
            if db != manifest["kindergarten_database"]:
                raise GardenStartError(
                    "garden database does not match the manifest")
            inspect_garden_schema(conn, db=db)
            inspect_collaboration_extended(
                conn, db=manifest["collab_database"],
                expect_header_db_name=manifest["collab_database"])
            check_pair(conn, manifest=manifest, fp=fp)
        protection = GardenProtection(resolved_manifest, manifest)
        protection.engine = engine
        app = create_app(engine=engine, master_key=master, origin=origin,
                         isolated=True, personal_enabled=True,
                         protection=protection,
                         verify_interval_ms=verify_interval_ms)
    except BaseException:
        engine.dispose()
        raise
    _wrap_lifespan(app, engine)
    app.state.garden_protection = protection
    return GardenService(app=app, engine=engine,
                         state={"manifest_fp": fp,
                                "generation": manifest["generation"],
                                "personal_enabled": True},
                         private_root=private)
