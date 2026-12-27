"""P3-close-01 joint protection on real services (Windows-friendly chain).

Two dedicated empty MySQL 8.4 databases on ONE instance and ONE controlled
account (``KGM_CLOSE_C_URL`` collaboration, ``KGM_CLOSE_G_URL``
kindergarten).  Installation is explicit; presetting is synthetic; the real
register -> audit -> class-selection flow runs through the production
kindergarten app built directly with ``create_app(..., protection=...,
personal_enabled=True, isolated=True)``; the explicit trusted command binds
and opens.  Numbered test names form one ordered chain (unittest sorts by
name); the temporary synthetic workdir is kept as evidence.

Skipped entirely when either URL is missing.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.collaboration.config import CollaborationSettings
from app.collaboration.errors import CollaborationError
from app.collaboration.lifecycle import build_collaboration_service
from app.collaboration.models import School, Teacher, TeacherToken
from app.collaboration.security import (
    TeacherPrincipal,
    digest_bearer_token,
)
from app.collaboration.start_over import StartOverReceipt, start_over
from app.kindergarten.app import create_app as create_garden_app
from app.kindergarten.identity import (
    provision_admin,
    provision_class,
    reserve_teacher,
)
from app.kindergarten.security import provision_device, provision_person
from app.p3_close import service as p3_service
from app.p3_close.anchor import AnchorError

ORIGIN = "http://127.0.0.1:39151"
PEPPER = "synthetic-close-pepper-0123456789abcdef"
PREVIEW = "synthetic-close-preview-0123456789abcdef"


def _urls():
    return (os.environ.get("KGM_CLOSE_C_URL", "").strip(),
            os.environ.get("KGM_CLOSE_G_URL", "").strip())


def _db_name(url):
    return make_url(url).database


def _fresh_engine(url):
    parsed = make_url(url)
    if parsed.drivername != "mysql+pymysql" or parsed.host not in (
            "127.0.0.1", "localhost"):
        raise AssertionError("isolated MySQL loopback required")
    engine = create_engine(url, hide_parameters=True,
                           isolation_level="READ COMMITTED")
    with engine.connect() as conn:
        version = str(conn.scalar(text("SELECT VERSION()")))
        tables = int(conn.scalar(text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE()")))
    if not version.startswith("8.4."):
        raise AssertionError("MySQL 8.4 required")
    if tables != 0:
        raise AssertionError("fresh empty isolated database required")
    return engine


def _scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def _write_manifest(path, *, generation, instance_uuid, collab_database,
                    kindergarten_database, school_id, mappings,
                    personal_enabled=True):
    manifest = {
        "schema": 1,
        "generation": generation,
        "instance_uuid": instance_uuid,
        "collab_database": collab_database,
        "kindergarten_database": kindergarten_database,
        "school_id": school_id,
        "features": {"personal_enabled": personal_enabled},
        "mappings": mappings,
    }
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def sign_in(browser, teacher, password, pairing=""):
    answer = browser.post("/api/web/login", json=dict(
        teacher=teacher, password=password, pairing=pairing))
    assert answer.status_code == 200, answer.text
    auth = answer.json()
    browser.headers["X-KG-Page"] = auth["guard"]
    return auth


def _payload(auth, *, date, plan_id, baseline, op_no, body):
    return {"schema": 1, "identity": auth["identity"],
            "key_version": auth["key_version"], "date": date,
            "plan_id": plan_id, "baseline": baseline, "op_no": op_no,
            "body": body,
            "content_fp": hashlib.sha256(
                body.encode("utf-8")).hexdigest()}


@unittest.skipUnless(all(_urls()),
                     "set KGM_CLOSE_C_URL and KGM_CLOSE_G_URL to two fresh "
                     "empty isolated MySQL 8.4 databases on one instance")
class JointCloseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        c_url, g_url = _urls()
        cls.c_url, cls.g_url = c_url, g_url
        cls.engine_c = _fresh_engine(c_url)
        cls.engine_g = _fresh_engine(g_url)
        cls.addClassCleanup(cls.engine_c.dispose)
        cls.addClassCleanup(cls.engine_g.dispose)
        p3_service.install_collab_schema(cls.engine_c)
        p3_service.install_garden_schema(cls.engine_g)
        cls.instance_uuid = _scalar(cls.engine_c, "SELECT @@server_uuid")
        assert _scalar(cls.engine_g, "SELECT @@server_uuid") == cls.instance_uuid
        cls.school_id = uuid4()
        cls.ref_a, cls.ref_b, cls.ref_c, cls.ref_d = (
            uuid4(), uuid4(), uuid4(), uuid4())
        cls.SessionC = sessionmaker(bind=cls.engine_c, autoflush=False,
                                    expire_on_commit=False)
        with cls.SessionC() as session:
            with session.begin():
                session.add(School(id=cls.school_id, name="收口幼儿园"))
                session.flush()
                for index, teacher in enumerate(
                        (cls.ref_a, cls.ref_b, cls.ref_c)):
                    session.add(Teacher(id=teacher,
                                        school_id=cls.school_id,
                                        display_name="老师%s" % index))
                session.flush()
        cls.master_key = secrets.token_bytes(32)
        cls.pw = {}
        for label in ("GD-A", "GD-B", "GD-X", "admin"):
            cls.pw[label] = secrets.token_urlsafe(20)
        with cls.engine_g.begin() as conn:
            provision_person(conn, "GD-A", cls.pw["GD-A"], site="CL1",
                             kindergarten="收口园", class_id="CL101",
                             profile_id="PGA")
            provision_person(conn, "GD-B", cls.pw["GD-B"], site="CL1",
                             kindergarten="收口园", class_id="CL101",
                             profile_id="PGB")
            provision_person(conn, "GD-X", cls.pw["GD-X"], site="CL1",
                             kindergarten="收口园", class_id="CL201",
                             profile_id="PGX")
            provision_class(conn, "CL101", "收口一班", site="CL1",
                            kindergarten="收口园")
            provision_class(conn, "CL201", "收口二班", site="CL1",
                            kindergarten="收口园")
            provision_admin(conn, "close-admin", cls.pw["admin"],
                            site="CL1", kindergarten="收口园")
            reserve_teacher(conn, "GD-A")
            reserve_teacher(conn, "GD-B")
        cls.workdir = Path(tempfile.mkdtemp(prefix="p3close-"))
        cls.mapping_a = {"teacher_id": cls.ref_a.hex, "account": "甲账号",
                         "site": "CL1", "kindergarten": "收口园",
                         "teacher": "GD-A", "profile_id": "PGA"}
        cls.mapping_b = {"teacher_id": cls.ref_b.hex, "account": "乙账号",
                         "site": "CL1", "kindergarten": "收口园",
                         "teacher": "GD-B", "profile_id": "PGB"}
        cls.mapping_d = {"teacher_id": cls.ref_d.hex, "account": "丁账号",
                         "site": "CL1", "kindergarten": "收口园",
                         "teacher": "GD-D", "profile_id": "PGD"}
        cls.manifest_path = _write_manifest(
            cls.workdir / "close.json",
            generation=secrets.token_hex(16),
            instance_uuid=cls.instance_uuid,
            collab_database=_db_name(c_url),
            kindergarten_database=_db_name(g_url),
            school_id=cls.school_id.hex,
            mappings=[cls.mapping_a, cls.mapping_b, cls.mapping_d])
        with cls.engine_c.begin() as conn:
            p3_service.ensure_anchor(conn, "collab",
                                     manifest_path=str(cls.manifest_path))
        with cls.engine_g.begin() as conn:
            p3_service.ensure_anchor(conn, "kindergarten",
                                     manifest_path=str(cls.manifest_path))
        cls.settings = CollaborationSettings(
            database_url=c_url, token_pepper=PEPPER, preview_secret=PREVIEW)
        cls.protection = p3_service.build_protection(str(cls.manifest_path))
        cls.collab = build_collaboration_service(cls.settings,
                                                 protection=cls.protection)
        cls.addClassCleanup(cls.collab.shutdown)
        cls.garden_app = create_garden_app(
            engine=cls.engine_g, master_key=cls.master_key, origin=ORIGIN,
            isolated=True, personal_enabled=True, protection=cls.protection)
        cls.garden_client = TestClient(cls.garden_app, base_url=ORIGIN,
                                       headers={"Origin": ORIGIN})
        cls.collab_client = TestClient(cls.collab.app)
        cls.account_id = {}
        for label, mapping in (("甲账号", cls.mapping_a),
                               ("乙账号", cls.mapping_b)):
            cls.pw[label] = secrets.token_urlsafe(20)
            answer = cls.garden_client.post("/api/web/register", json={
                "site": mapping["site"],
                "kindergarten": mapping["kindergarten"],
                "account": label,
                "display_name": mapping["teacher"] + "显示名",
                "password": cls.pw[label]})
            assert answer.status_code == 201, answer.text
            cls.account_id[label] = answer.json()["account_id"]
        admin = cls.garden_client.post("/api/kind/login", json={
            "admin_id": "close-admin", "password": cls.pw["admin"]})
        assert admin.status_code == 200, admin.text
        for label, mapping in (("甲账号", cls.mapping_a),
                               ("乙账号", cls.mapping_b)):
            answer = cls.garden_client.post(
                "/api/kind/admin/registrations/" + cls.account_id[label],
                json={"decision": "approve", "teacher": mapping["teacher"]})
            assert answer.status_code == 200, answer.text
            answer = cls.garden_client.post("/api/web/me/class", json={
                "account": label, "password": cls.pw[label],
                "class_id": "CL101"})
            assert answer.status_code == 200, answer.text
        with cls.engine_g.begin() as conn:
            cls.opened_a = p3_service.build_protection(
                str(cls.manifest_path)).bind_and_open(
                conn, teacher_ref=cls.ref_a, account="甲账号")
        assert cls.opened_a["teacher"] == "GD-A"
        cls.active_manifest = str(cls.manifest_path)

    def _garden_seat(self, teacher, password, prefix="DEVJ", app=None):
        target = (app or self.garden_app)
        seat = TestClient(target, base_url=ORIGIN,
                          headers={"Origin": ORIGIN})
        with self.engine_g.begin() as conn:
            pairing = provision_device(conn, prefix + "-" + secrets.token_hex(4))
        auth = sign_in(seat, teacher, password, pairing)
        return seat, auth

    def _collab_token(self, teacher_ref):
        token = secrets.token_urlsafe(32)
        with self.SessionC() as session:
            with session.begin():
                session.add(TeacherToken(
                    id=uuid4(), teacher_id=teacher_ref,
                    token_hash=digest_bearer_token(token, PEPPER)))
        return token

    def test_01_startup_and_personal_flag(self):
        self.assertEqual(
            self.collab_client.get("/api/collaboration/health").status_code, 200)
        seat, auth = self._garden_seat("甲账号", self.pw["甲账号"], "DEVJ1")
        try:
            self.assertEqual(auth.get("personal_schema"), 1)
            session = seat.get("/api/web/session")
            self.assertEqual(session.status_code, 200)
            self.assertEqual(session.json().get("personal_schema"), 1)
            self.assertEqual(auth["identity"]["teacher"], "GD-A")
            self.assertEqual(auth["identity"]["class_id"], "CL101")
        finally:
            seat.close()

    def test_02_personal_records_and_workday_compat(self):
        seat, auth = self._garden_seat("甲账号", self.pw["甲账号"], "DEVJ2")
        try:
            made = seat.post("/api/web/personal/daily/versions", json=_payload(
                auth, date="2026-12-28", plan_id=None, baseline=0,
                op_no="JC-1", body="联调新日稿"))
            self.assertEqual(made.status_code, 200, made.text)
            self.assertEqual(made.json()["version"], 1)
            replay = seat.post("/api/web/personal/daily/versions",
                               json=_payload(auth, date="2026-12-28",
                                             plan_id=None, baseline=0,
                                             op_no="JC-1", body="联调新日稿"))
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.json(), made.json())
            self.assertEqual(
                seat.get("/api/web/personal/changes").status_code, 200)
            old_payload = {"plan_id": auth["plan_id"],
                           "identity": auth["identity"],
                           "key_version": auth["key_version"],
                           "op_no": "JD-1", "baseline": auth["head"],
                           "body": "联调工作日稿",
                           "content_fp": hashlib.sha256(
                               "联调工作日稿".encode("utf-8")).hexdigest()}
            legacy = seat.post("/api/web/daily-plans/versions",
                               json=old_payload)
            self.assertEqual(legacy.status_code, 200, legacy.text)
            self.assertNotIn("schema", legacy.json())
            self.assertEqual(legacy.json()["version"], auth["head"] + 1)
            op = seat.get("/api/web/personal/operations/JD-1")
            self.assertEqual(op.status_code, 200)
            self.assertEqual(op.json()["kind"], "upsert")
            self.assertEqual(op.json()["version"], auth["head"] + 1)
        finally:
            seat.close()

    def test_03_linked_reset_refused(self):
        token = self._collab_token(self.ref_a)
        request_id = uuid4()
        answer = self.collab_client.post(
            "/api/collaboration/me/start-over",
            headers={"Authorization": "Bearer " + token,
                     "X-KGM-Start-Over-Request": str(request_id),
                     "X-KGM-Start-Over-Verify": "v" * 32})
        self.assertEqual(answer.status_code, 409, answer.text)
        self.assertEqual(answer.json()["error"]["code"], "GARDEN_LINKED")
        with self.SessionC() as session:
            self.assertIsNone(session.get(StartOverReceipt, str(request_id)))
            self.assertIsNotNone(session.get(Teacher, self.ref_a))
        self.assertEqual(_scalar(
            self.engine_c, "SELECT COUNT(*) FROM garden_links "
            "WHERE teacher_id = :t", t=self.ref_a.hex), 1)

    def test_04_unlinked_reset_proves_receipt(self):
        token = self._collab_token(self.ref_c)
        request_id = uuid4()
        answer = self.collab_client.post(
            "/api/collaboration/me/start-over",
            headers={"Authorization": "Bearer " + token,
                     "X-KGM-Start-Over-Request": str(request_id),
                     "X-KGM-Start-Over-Verify": "v" * 32})
        self.assertEqual(answer.status_code, 200, answer.text)
        counts = answer.json()
        self.assertIn("revoked_tokens", counts)
        proof = self.collab_client.get(
            "/api/collaboration/start-over/" + str(request_id),
            headers={"X-KGM-Start-Over-Verify": "v" * 32})
        self.assertEqual(proof.status_code, 200, proof.text)
        self.assertEqual({key: proof.json()[key] for key in counts}, counts)
        with self.SessionC() as session:
            self.assertIsNone(session.get(Teacher, self.ref_c))

    def test_05_audit_mapping_mismatch_refused(self):
        created = self.garden_client.post("/api/web/register", json={
            "site": "CL1", "kindergarten": "收口园", "account": "丁账号",
            "display_name": "丁老师",
            "password": secrets.token_urlsafe(20)})
        self.assertEqual(created.status_code, 201, created.text)
        account_id = created.json()["account_id"]
        refused = self.garden_client.post(
            "/api/kind/admin/registrations/" + account_id,
            json={"decision": "approve", "teacher": "GD-X"})
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()["error"]["code"],
                         "GARDEN_MAPPING_MISMATCH")

    def test_06_link_and_reset_race_on_b(self):
        request_id = uuid4()
        principal_b = TeacherPrincipal(
            teacher_id=self.ref_b, school_id=self.school_id,
            display_name="乙老师", school_name="收口幼儿园",
            token_id=uuid4())
        results = {}
        barrier = threading.Barrier(2)

        def do_reset():
            barrier.wait(timeout=15)
            try:
                with self.SessionC() as session:
                    start_over(session, principal_b, request_id=request_id,
                               verify_hash="r" * 64,
                               protection=self.protection)
                results["reset"] = "ok"
            except CollaborationError as exc:
                results["reset"] = (exc.status_code, exc.code)

        def do_link():
            barrier.wait(timeout=15)
            try:
                with self.engine_g.begin() as conn:
                    p3_service.build_protection(
                        str(self.manifest_path)).bind_and_open(
                        conn, teacher_ref=self.ref_b, account="乙账号")
                results["link"] = "ok"
            except AnchorError as exc:
                results["link"] = (exc.status_code, exc.code)

        threads = [threading.Thread(target=do_reset),
                   threading.Thread(target=do_link)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertNotIn(None, results.values())
        self.assertEqual("ok" in results.values(), True, results)
        if results["link"] == "ok":
            self.assertEqual(results["reset"], (409, "GARDEN_LINKED"))
            with self.SessionC() as session:
                self.assertIsNone(
                    session.get(StartOverReceipt, str(request_id)))
                self.assertIsNotNone(session.get(Teacher, self.ref_b))
            self.assertEqual(_scalar(
                self.engine_g, "SELECT COUNT(*) FROM kg_personal_epoch "
                "WHERE teacher = 'GD-B'"), 1)
        else:
            self.assertEqual(results["link"], (404, "TEACHER_NOT_FOUND"))
            with self.SessionC() as session:
                self.assertIsNotNone(
                    session.get(StartOverReceipt, str(request_id)))
                self.assertIsNone(session.get(Teacher, self.ref_b))
            self.assertEqual(_scalar(
                self.engine_c, "SELECT COUNT(*) FROM garden_links "
                "WHERE teacher_id = :t", t=self.ref_b.hex), 0)
            self.assertEqual(_scalar(
                self.engine_g, "SELECT COUNT(*) FROM kg_garden_link "
                "WHERE teacher_ref = :t", t=self.ref_b.hex), 0)
            self.assertEqual(_scalar(
                self.engine_g, "SELECT COUNT(*) FROM kg_personal_plan "
                "WHERE teacher = 'GD-B'"), 0)

    def test_07_deactivate_keeps_protection(self):
        off = self.garden_client.post(
            "/api/kind/admin/accounts/" + self.account_id["甲账号"]
            + "/deactivate", json={})
        self.assertEqual(off.status_code, 200, off.text)
        token = self._collab_token(self.ref_a)
        answer = self.collab_client.post(
            "/api/collaboration/me/start-over",
            headers={"Authorization": "Bearer " + token,
                     "X-KGM-Start-Over-Request": str(uuid4()),
                     "X-KGM-Start-Over-Verify": "v" * 32})
        self.assertEqual(answer.status_code, 409, answer.text)
        self.assertEqual(answer.json()["error"]["code"], "GARDEN_LINKED")
        seat, auth = self._garden_seat("GD-X", self.pw["GD-X"], "DEVJ3")
        try:
            self.assertIsNone(auth.get("personal_schema"))
            pending = seat.get("/api/web/personal/changes")
            self.assertEqual(pending.status_code, 409)
            self.assertEqual(pending.json()["error"]["code"],
                             "PERSONAL_NOT_READY")
            self.assertEqual(seat.get("/api/web/session").status_code, 200)
        finally:
            seat.close()

    def test_08_anchor_damage_refuses_and_repairs(self):
        seat, _ = self._garden_seat("GD-X", self.pw["GD-X"], "DEVJ4")
        try:
            with self.engine_g.begin() as conn:
                conn.execute(text(
                    "DELETE FROM kg_garden_anchor "
                    "WHERE anchor_id = 'kindergarten'"))
            broken = seat.get("/api/web/session")
            self.assertEqual(broken.status_code, 503, broken.text)
            self.assertEqual(broken.json()["error"]["code"],
                             "GARDEN_PROTECTION_UNAVAILABLE")
            token = self._collab_token(self.ref_a)
            answer = self.collab_client.post(
                "/api/collaboration/me/start-over",
                headers={"Authorization": "Bearer " + token,
                         "X-KGM-Start-Over-Request": str(uuid4()),
                         "X-KGM-Start-Over-Verify": "v" * 32})
            self.assertEqual(answer.status_code, 503, answer.text)
            self.assertEqual(answer.json()["error"]["code"],
                             "GARDEN_PROTECTION_UNAVAILABLE")
            with self.assertRaises(AnchorError) as caught:
                build_collaboration_service(
                    self.settings,
                    protection=p3_service.build_protection(
                        str(self.manifest_path)))
            self.assertEqual(caught.exception.code,
                             "GARDEN_PROTECTION_UNAVAILABLE")
        finally:
            seat.close()
        with self.engine_g.begin() as conn:
            p3_service.ensure_anchor(conn, "kindergarten",
                                     manifest_path=str(self.manifest_path))
        seat2, _ = self._garden_seat("GD-X", self.pw["GD-X"], "DEVJ5")
        try:
            self.assertEqual(seat2.get("/api/web/session").status_code, 200)
        finally:
            seat2.close()

    def test_09_structure_negatives_refuse_startup(self):
        protection_now = p3_service.build_protection(self.active_manifest)
        with self.engine_g.begin() as conn:
            self.assertIn("links", protection_now.verify_garden(conn))
        statements = [
            ("garden", "ALTER TABLE kg_garden_link "
                       "ADD COLUMN extra_flag INT NULL",
             "ALTER TABLE kg_garden_link DROP COLUMN extra_flag"),
            ("garden", "ALTER TABLE kg_person CHANGE COLUMN profile_id "
                       "profile_id_x VARCHAR(64) NOT NULL",
             "ALTER TABLE kg_person CHANGE COLUMN profile_id_x "
             "profile_id VARCHAR(64) NOT NULL"),
            ("collab", "ALTER TABLE garden_anchor "
                       "ADD COLUMN extra_flag INT NULL",
             "ALTER TABLE garden_anchor DROP COLUMN extra_flag"),
        ]
        for side, apply_sql, revert_sql in statements:
            engine = self.engine_g if side == "garden" else self.engine_c
            with engine.begin() as conn:
                conn.exec_driver_sql(apply_sql)
            try:
                with self.assertRaises(AnchorError) as caught:
                    build_collaboration_service(
                        self.settings, protection=protection_now)
                self.assertEqual(caught.exception.code,
                                 "GARDEN_PROTECTION_UNAVAILABLE")
            finally:
                with engine.begin() as conn:
                    conn.exec_driver_sql(revert_sql)
            with self.engine_g.begin() as conn:
                self.assertIn("links",
                              protection_now.verify_garden(conn))

    def _anchors(self):
        with self.engine_c.connect() as conn:
            c_row = conn.execute(text(
                "SELECT generation, manifest_fp, instance_uuid, db_name, "
                "links_fp FROM garden_anchor WHERE anchor_id = 'collab'"
            )).mappings().first()
        with self.engine_g.connect() as conn:
            g_row = conn.execute(text(
                "SELECT generation, manifest_fp, instance_uuid, db_name, "
                "links_fp FROM kg_garden_anchor "
                "WHERE anchor_id = 'kindergarten'"
            )).mappings().first()
        return dict(c_row), dict(g_row)

    def _link_marks(self):
        with self.engine_g.connect() as conn:
            rows = conn.execute(text(
                "SELECT teacher_ref, generation, manifest_fp "
                "FROM kg_garden_link ORDER BY teacher_ref")).mappings().all()
        return [dict(row) for row in rows]

    def _header_db(self):
        return _scalar(self.engine_c,
                       "SELECT db_name FROM collaboration_schema_migrations "
                       "WHERE version = 15")

    def _principal(self, ref, name="老师0"):
        return TeacherPrincipal(teacher_id=ref, school_id=self.school_id,
                                display_name=name, school_name="收口幼儿园",
                                token_id=uuid4())

    def test_10_link_field_mismatch_refused(self):
        protection_now = p3_service.build_protection(self.active_manifest)
        original_account_id = _scalar(
            self.engine_g, "SELECT account_id FROM kg_garden_link "
            "WHERE teacher_ref = :t", t=self.ref_a.hex)
        original_account = _scalar(
            self.engine_c, "SELECT account FROM garden_links "
            "WHERE teacher_id = :t", t=self.ref_a.hex)
        with self.engine_g.begin() as conn:
            conn.execute(text(
                "UPDATE kg_garden_link SET account_id = :v "
                "WHERE teacher_ref = :t"), {"v": "f" * 32, "t": self.ref_a.hex})
        try:
            with self.assertRaises(AnchorError) as caught:
                with self.engine_g.begin() as conn:
                    protection_now.verify_garden(conn)
            self.assertEqual(caught.exception.code,
                             "GARDEN_PROTECTION_UNAVAILABLE")
            with self.SessionC() as session:
                with self.assertRaises(CollaborationError) as refused:
                    start_over(session, self._principal(self.ref_a),
                               request_id=uuid4(), verify_hash="r" * 64,
                               protection=protection_now)
            self.assertEqual(refused.exception.status_code, 503)
        finally:
            with self.engine_g.begin() as conn:
                conn.execute(text(
                    "UPDATE kg_garden_link SET account_id = :v "
                    "WHERE teacher_ref = :t"),
                    {"v": original_account_id, "t": self.ref_a.hex})
        with self.engine_c.begin() as conn:
            conn.execute(text(
                "UPDATE garden_links SET account = :v "
                "WHERE teacher_id = :t"),
                {"v": "别账号", "t": self.ref_a.hex})
        try:
            with self.assertRaises(AnchorError) as caught2:
                with self.engine_g.begin() as conn:
                    protection_now.verify_garden(conn)
            self.assertEqual(caught2.exception.code,
                             "GARDEN_PROTECTION_UNAVAILABLE")
        finally:
            with self.engine_c.begin() as conn:
                conn.execute(text(
                    "UPDATE garden_links SET account = :v "
                    "WHERE teacher_id = :t"),
                    {"v": original_account, "t": self.ref_a.hex})
        with self.engine_g.begin() as conn:
            self.assertIn("links", protection_now.verify_garden(conn))

    def test_11_tamper_rebind_refused_then_rotation(self):
        protection_now = p3_service.build_protection(self.active_manifest)
        anchors_before = self._anchors()
        marks_before = self._link_marks()
        header_before = self._header_db()
        with self.engine_g.begin() as conn:
            conn.execute(text(
                "UPDATE kg_garden_anchor SET generation = :g "
                "WHERE anchor_id = 'kindergarten'"), {"g": "f" * 32})
        with self.assertRaises(AnchorError) as caught:
            with self.engine_g.begin() as conn:
                protection_now.verify_garden(conn)
        self.assertEqual(caught.exception.code, "GARDEN_GENERATION_MISMATCH")
        manifest2 = _write_manifest(
            self.workdir / "close2.json",
            generation=secrets.token_hex(16),
            instance_uuid=self.instance_uuid,
            collab_database=_db_name(self.c_url),
            kindergarten_database=_db_name(self.g_url),
            school_id=self.school_id.hex,
            mappings=[self.mapping_a, self.mapping_b, self.mapping_d])
        protection2 = p3_service.build_protection(str(manifest2))
        with self.assertRaises(AnchorError) as refused:
            with self.engine_g.begin() as conn:
                protection2.rebind(
                    conn, previous_manifest_path=self.active_manifest)
        self.assertEqual(refused.exception.code, "GARDEN_GENERATION_MISMATCH")
        after_c, after_g = self._anchors()
        self.assertEqual(after_g["generation"], "f" * 32)
        self.assertEqual(after_c, anchors_before[0])
        self.assertEqual(after_g["manifest_fp"],
                         anchors_before[1]["manifest_fp"])
        self.assertEqual(after_g["links_fp"], anchors_before[1]["links_fp"])
        self.assertEqual(self._link_marks(), marks_before)
        self.assertEqual(self._header_db(), header_before)
        with self.engine_g.begin() as conn:
            conn.execute(text(
                "UPDATE kg_garden_anchor SET generation = :g "
                "WHERE anchor_id = 'kindergarten'"),
                {"g": anchors_before[1]["generation"]})
        with self.engine_g.begin() as conn:
            self.assertIn("links", protection_now.verify_garden(conn))
        with self.engine_g.begin() as conn:
            protection2.rebind(
                conn, previous_manifest_path=self.active_manifest)
        with self.engine_g.begin() as conn:
            self.assertIn("links", protection2.verify_garden(conn))
        new_c, new_g = self._anchors()
        generation = protection2.manifest["generation"]
        self.assertEqual(new_c["generation"], generation)
        self.assertEqual(new_g["generation"], generation)
        self.assertEqual(new_c["manifest_fp"], protection2.fingerprint)
        self.assertEqual(new_g["manifest_fp"], protection2.fingerprint)
        self.assertEqual(new_c["links_fp"], new_g["links_fp"])
        for row in self._link_marks():
            self.assertEqual(row["generation"], generation)
            self.assertEqual(row["manifest_fp"], protection2.fingerprint)
        self.assertEqual(self._header_db(), _db_name(self.c_url))
        with self.assertRaises(AnchorError) as old:
            with self.engine_g.begin() as conn:
                protection_now.verify_garden(conn)
        self.assertEqual(old.exception.code, "GARDEN_GENERATION_MISMATCH")
        with self.assertRaises(AnchorError) as old_start:
            build_collaboration_service(self.settings,
                                        protection=protection_now)
        self.assertEqual(old_start.exception.code,
                         "GARDEN_GENERATION_MISMATCH")
        with self.SessionC() as session:
            with self.assertRaises(CollaborationError) as reset2:
                start_over(session, self._principal(self.ref_a),
                           request_id=uuid4(), verify_hash="r" * 64,
                           protection=protection2)
        self.assertEqual(reset2.exception.code, "GARDEN_LINKED")
        old_client = TestClient(self.garden_app, base_url=ORIGIN,
                                headers={"Origin": ORIGIN})
        with self.engine_g.begin() as conn:
            pairing = provision_device(conn, "DEVJ6-" + secrets.token_hex(4))
        old_login = old_client.post("/api/web/login", json={
            "teacher": "GD-X", "password": self.pw["GD-X"],
            "pairing": pairing})
        self.assertEqual(old_login.status_code, 409, old_login.text)
        self.assertEqual(old_login.json()["error"]["code"],
                         "GARDEN_GENERATION_MISMATCH")
        garden2 = create_garden_app(
            engine=self.engine_g, master_key=self.master_key, origin=ORIGIN,
            isolated=True, personal_enabled=True, protection=protection2)
        seat2, auth2 = self._garden_seat("GD-X", self.pw["GD-X"], "DEVJ7",
                                         app=garden2)
        try:
            self.assertIsNone(auth2.get("personal_schema"))
            self.assertEqual(seat2.get("/api/web/session").status_code, 200)
        finally:
            seat2.close()
        self.__class__.active_manifest = str(manifest2)
        self.__class__.active_protection = protection2

    def test_12_manifest_loss_refuses_runtime(self):
        protection_now = p3_service.build_protection(self.active_manifest)
        active = Path(self.active_manifest)
        moved = active.with_suffix(".moved")
        app_now = create_garden_app(
            engine=self.engine_g, master_key=self.master_key, origin=ORIGIN,
            isolated=True, personal_enabled=True, protection=protection_now)
        os.replace(active, moved)
        try:
            with self.assertRaises(AnchorError) as caught:
                with self.engine_g.begin() as conn:
                    protection_now.verify_garden(conn)
            self.assertEqual(caught.exception.code,
                             "GARDEN_PROTECTION_UNAVAILABLE")
            with self.SessionC() as session:
                with self.assertRaises(CollaborationError) as refused:
                    start_over(session, self._principal(self.ref_a),
                               request_id=uuid4(), verify_hash="r" * 64,
                               protection=protection_now)
            self.assertEqual(refused.exception.status_code, 503)
            self.assertEqual(refused.exception.code,
                             "GARDEN_PROTECTION_UNAVAILABLE")
            client = TestClient(app_now, base_url=ORIGIN,
                                headers={"Origin": ORIGIN})
            with self.engine_g.begin() as conn:
                pairing = provision_device(conn,
                                           "DEVJ8-" + secrets.token_hex(4))
            refused_login = client.post("/api/web/login", json={
                "teacher": "GD-X", "password": self.pw["GD-X"],
                "pairing": pairing})
            self.assertEqual(refused_login.status_code, 503,
                             refused_login.text)
            self.assertEqual(refused_login.json()["error"]["code"],
                             "GARDEN_PROTECTION_UNAVAILABLE")
        finally:
            os.replace(moved, active)
        with self.engine_g.begin() as conn:
            self.assertIn("links", protection_now.verify_garden(conn))
        with self.SessionC() as session:
            with self.assertRaises(CollaborationError) as again:
                start_over(session, self._principal(self.ref_a),
                           request_id=uuid4(), verify_hash="r" * 64,
                           protection=protection_now)
        self.assertEqual(again.exception.code, "GARDEN_LINKED")

    def test_13_missing_link_rows_with_epoch_refused(self):
        protection_now = p3_service.build_protection(self.active_manifest)
        with self.engine_c.connect() as conn:
            c_row = conn.execute(text(
                "SELECT teacher_id, site, kindergarten, account, linked_at "
                "FROM garden_links WHERE teacher_id = :t"),
                {"t": self.ref_a.hex}).mappings().first()
        with self.engine_g.connect() as conn:
            g_row = conn.execute(text(
                "SELECT * FROM kg_garden_link WHERE teacher_ref = :t"),
                {"t": self.ref_a.hex}).mappings().first()
        self.assertIsNotNone(c_row)
        self.assertIsNotNone(g_row)
        with self.engine_c.begin() as conn:
            conn.execute(text(
                "DELETE FROM garden_links WHERE teacher_id = :t"),
                {"t": self.ref_a.hex})
        with self.engine_g.begin() as conn:
            conn.execute(text(
                "DELETE FROM kg_garden_link WHERE teacher_ref = :t"),
                {"t": self.ref_a.hex})
        try:
            with self.assertRaises(AnchorError) as caught:
                with self.engine_g.begin() as conn:
                    protection_now.verify_garden(conn)
            self.assertEqual(caught.exception.code,
                             "GARDEN_PROTECTION_UNAVAILABLE")
            with self.SessionC() as session:
                with self.assertRaises(CollaborationError) as refused:
                    start_over(session, self._principal(self.ref_a),
                               request_id=uuid4(), verify_hash="r" * 64,
                               protection=protection_now)
            self.assertEqual(refused.exception.status_code, 503)
        finally:
            with self.engine_c.begin() as conn:
                conn.execute(text(
                    "INSERT INTO garden_links (teacher_id, site, "
                    "kindergarten, account, linked_at) VALUES (:teacher_id, "
                    ":site, :kindergarten, :account, :linked_at)"),
                    dict(c_row))
            columns = list(g_row.keys())
            with self.engine_g.begin() as conn:
                conn.execute(text(
                    "INSERT INTO kg_garden_link ("
                    + ", ".join("`%s`" % name for name in columns)
                    + ") VALUES ("
                    + ", ".join(":" + name for name in columns) + ")"),
                    dict(g_row))
        with self.engine_g.begin() as conn:
            self.assertIn("links", protection_now.verify_garden(conn))
        with self.SessionC() as session:
            with self.assertRaises(CollaborationError) as restored:
                start_over(session, self._principal(self.ref_a),
                           request_id=uuid4(), verify_hash="r" * 64,
                           protection=protection_now)
        self.assertEqual(restored.exception.code, "GARDEN_LINKED")

    def test_14_plain_independent_startup_refuses_extension(self):
        with self.assertRaises(Exception) as caught:
            build_collaboration_service(self.settings)
        self.assertIn("not allowed to start", str(caught.exception))

    def test_15_disabled_personal_same_target_still_protects(self):
        manifest3 = _write_manifest(
            self.workdir / "close3.json",
            generation=secrets.token_hex(16),
            instance_uuid=self.instance_uuid,
            collab_database=_db_name(self.c_url),
            kindergarten_database=_db_name(self.g_url),
            school_id=self.school_id.hex,
            personal_enabled=False,
            mappings=[self.mapping_a, self.mapping_b, self.mapping_d])
        protection3 = p3_service.build_protection(str(manifest3))
        with self.engine_g.begin() as conn:
            protection3.rebind(
                conn, previous_manifest_path=self.active_manifest)
        with self.engine_g.begin() as conn:
            self.assertIn("links", protection3.verify_garden(conn))
        with self.SessionC() as session:
            with self.assertRaises(CollaborationError) as refused:
                start_over(session, self._principal(self.ref_a),
                           request_id=uuid4(), verify_hash="r" * 64,
                           protection=protection3)
        self.assertEqual(refused.exception.code, "GARDEN_LINKED")
        garden3 = create_garden_app(
            engine=self.engine_g, master_key=self.master_key, origin=ORIGIN,
            isolated=True, personal_enabled=False, protection=protection3)
        client = TestClient(garden3, base_url=ORIGIN,
                            headers={"Origin": ORIGIN})
        with self.engine_g.begin() as conn:
            pairing = provision_device(conn,
                                       "DEVJ9-" + secrets.token_hex(4))
        auth = sign_in(client, "GD-X", self.pw["GD-X"], pairing)
        self.assertIsNone(auth.get("personal_schema"))
        session = client.get("/api/web/session")
        self.assertEqual(session.status_code, 200)
        self.assertIsNone(session.json().get("personal_schema"))
        self.assertEqual(
            client.get("/api/web/personal/changes").status_code, 404)
        old_payload = {
            "plan_id": auth["plan_id"], "identity": auth["identity"],
            "key_version": auth["key_version"], "op_no": "OFF-1",
            "baseline": auth["head"], "body": "关停禁写",
            "content_fp": hashlib.sha256(
                "关停禁写".encode("utf-8")).hexdigest()}
        blocked = client.post("/api/web/daily-plans/versions",
                              json=old_payload)
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertEqual(blocked.json()["error"]["code"],
                         "PERSONAL_NOT_READY")
        out = client.post("/api/web/logout", json={})
        self.assertEqual(out.status_code, 200, out.text)
        self.assertEqual(out.json(), {"revoked": True})

    def test_16_garden_service_refuses_disabled_personal(self):
        path = _write_manifest(
            self.workdir / "service-off.json",
            generation=secrets.token_hex(16),
            instance_uuid=self.instance_uuid,
            collab_database=_db_name(self.c_url),
            kindergarten_database=_db_name(self.g_url),
            school_id=self.school_id.hex,
            personal_enabled=False,
            mappings=[])
        with self.assertRaises(p3_service.GardenStartError):
            p3_service.build_garden_service(
                database_url=self.g_url, private_root=str(self.workdir),
                origin=ORIGIN, manifest_path=str(path))



class ManifestValidationTests(unittest.TestCase):
    """Offline manifest validation (no database required)."""

    def _manifest(self, mappings):
        return {
            "schema": 1,
            "generation": "a" * 32,
            "instance_uuid": "synthetic-instance",
            "collab_database": "close_collab",
            "kindergarten_database": "close_garden",
            "school_id": "b" * 32,
            "features": {"personal_enabled": True},
            "mappings": mappings,
        }

    def _mapping(self, teacher_id, account, teacher, site="CL1"):
        return {"teacher_id": teacher_id, "account": account,
                "site": site, "kindergarten": "收口园",
                "teacher": teacher, "profile_id": "P-" + teacher}

    def test_valid_manifest_accepted(self):
        from app.p3_close.manifest import validate_manifest
        manifest = self._manifest([
            self._mapping("1" * 32, "甲账号", "GD-A"),
            self._mapping("2" * 32, "乙账号", "GD-B"),
        ])
        self.assertIs(validate_manifest(manifest), manifest)

    def test_rejects_duplicate_garden_teacher_mapping(self):
        from app.p3_close.manifest import validate_manifest
        duplicate = self._manifest([
            self._mapping("1" * 32, "甲账号", "GD-A"),
            self._mapping("2" * 32, "乙账号", "GD-A"),
        ])
        with self.assertRaises(RuntimeError):
            validate_manifest(duplicate)

    def test_rejects_duplicate_collab_teacher_or_account(self):
        from app.p3_close.manifest import validate_manifest
        for mappings in (
                [self._mapping("1" * 32, "甲账号", "GD-A"),
                 self._mapping("1" * 32, "乙账号", "GD-B")],
                [self._mapping("1" * 32, "甲账号", "GD-A"),
                 self._mapping("2" * 32, "甲账号", "GD-B")]):
            with self.assertRaises(RuntimeError):
                validate_manifest(self._manifest(mappings))

    def test_same_garden_teacher_other_site_allowed(self):
        from app.p3_close.manifest import validate_manifest
        manifest = self._manifest([
            self._mapping("1" * 32, "甲账号", "GD-A", site="CL1"),
            self._mapping("2" * 32, "乙账号", "GD-A", site="CL2"),
        ])
        self.assertIs(validate_manifest(manifest), manifest)



class VerifyIntervalTests(unittest.TestCase):
    """Offline KGM_GARDEN_VERIFY_INTERVAL_MS parsing (no database)."""

    def test_absent_keeps_default(self):
        self.assertIsNone(p3_service.parse_verify_interval_ms(None))

    def test_positive_integer_values_accepted(self):
        self.assertEqual(p3_service.parse_verify_interval_ms("300000"),
                         300000)
        self.assertEqual(p3_service.parse_verify_interval_ms(" 1 "), 1)

    def test_invalid_values_refused_without_echoing(self):
        for raw in ("", "   ", "abc", "0", "00", "-5", "+5", "1.5",
                    "1e3", "3 4", "300000ms", "\u0663"):
            with self.assertRaises(p3_service.GardenStartError) as caught:
                p3_service.parse_verify_interval_ms(raw)
            self.assertNotIn(str(raw).strip() or "EMPTY",
                             str(caught.exception))

    def test_startup_reads_env_and_refuses_invalid(self):
        path = _write_manifest(
            Path(tempfile.mkdtemp(prefix="p3close-verify-")) / "m.json",
            generation="a" * 32, instance_uuid="synthetic-instance",
            collab_database="close_collab",
            kindergarten_database="close_garden",
            school_id="b" * 32, mappings=[])
        env = p3_service.GARDEN_VERIFY_INTERVAL_ENV
        saved = os.environ.get(env)
        try:
            os.environ[env] = "-1"
            with self.assertRaises(p3_service.GardenStartError):
                p3_service.build_garden_service(manifest_path=str(path))
            os.environ[env] = "300000"
            with self.assertRaises(RuntimeError) as caught:
                p3_service.build_garden_service(manifest_path=str(path))
            self.assertIn(p3_service.GARDEN_URL_ENV, str(caught.exception))
        finally:
            if saved is None:
                os.environ.pop(env, None)
            else:
                os.environ[env] = saved


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
