"""P2.4 offline manifest/downloads and P2.5 verification window fields.

The manifest reads the real kg_version rows for the current term
(record_id = plan_id) and the trusted-fixture past-term text/original
images from 0003 tables.  Every access goes through the normal session,
guard and class chain; digests, sizes and availability are validated from
stored bytes.  Uses a fresh dedicated database (KGM_P26C_TEST_URL).
"""
import base64
import hashlib
import os
from pathlib import Path
import secrets

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.kindergarten.app import create_app
from app.kindergarten.db import check_engine
from app.kindergarten.offline import (provision_offline_attachment,
                                      provision_offline_record,
                                      provision_term)
from app.kindergarten.security import provision_device, provision_person

ORIGIN = "http://127.0.0.1:39131"
MYSQL = Path(__file__).resolve().parents[2] / "migrations_kindergarten/mysql"
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-original-image-png"
JPG = b"\xff\xd8\xff\xe0" + b"synthetic-original-image-jpeg"


def install_p3c(engine):
    with engine.begin() as conn:
        for name in ("0001_initial.sql", "0002_kindergarten_identity.sql",
                     "0003_offline.sql"):
            for statement in (MYSQL / name).read_text(
                    encoding="utf-8").split(";"):
                if statement.strip():
                    conn.exec_driver_sql(statement)


@pytest.fixture(scope="session")
def garden_c(request):
    if hasattr(request.session, "_p26c_garden"):
        yield request.session._p26c_garden
        return
    value = os.environ.get("KGM_P26C_TEST_URL")
    if not value:
        pytest.skip("isolated P3c MySQL target not supplied")
    url = make_url(value)
    if url.drivername != "mysql+pymysql" or url.host not in ("127.0.0.1", "localhost"):
        pytest.fail("isolated MySQL loopback required")
    engine = create_engine(url, hide_parameters=True, isolation_level="READ COMMITTED")
    try:
        check_engine(engine)
        assert not inspect(engine).get_table_names() and not inspect(engine).get_view_names()
        install_p3c(engine)
        master = secrets.token_bytes(32)
        app = create_app(engine=engine, master_key=master, origin=ORIGIN, isolated=True)
        request.session._p26c_garden = (engine, app)
        yield engine, app
    finally:
        engine.dispose()


def client(app):
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def sign_in(browser, teacher, password, pairing=""):
    answer = browser.post("/api/web/login", json=dict(
        teacher=teacher, password=password, pairing=pairing))
    assert answer.status_code == 200
    auth = answer.json()
    browser.headers["X-KG-Page"] = auth["guard"]
    return auth


def _pairing(engine):
    with engine.begin() as conn:
        return provision_device(conn, "DEVOFF-" + secrets.token_hex(4))


@pytest.fixture(scope="module")
def campus(garden_c):
    engine, app = garden_c
    pw_a = secrets.token_urlsafe(24)
    pw_b = secrets.token_urlsafe(24)
    pw_nt = secrets.token_urlsafe(24)
    with engine.begin() as conn:
        provision_person(conn, "OF-A", pw_a, site="OF1", kindergarten="离线园",
                         class_id="OF101", profile_id="POFA")
        provision_person(conn, "OF-B", pw_b, site="OF1", kindergarten="离线园",
                         class_id="OF101", profile_id="POFB")
        provision_person(conn, "OF-NT", pw_nt, site="OF9",
                         kindergarten="无学期园", class_id="OF901",
                         profile_id="POFNT")
        plan_a = conn.execute(text(
            "SELECT plan_id FROM kg_person WHERE teacher='OF-A'")).scalar()
        provision_term(conn, site="OF1", kindergarten="离线园",
                       term_id="OF-T1", name="2026秋",
                       calendar="2026-09-01~2027-01-31 合成校历", current=True)
        provision_term(conn, site="OF1", kindergarten="离线园",
                       term_id="OF-T0", name="2026春",
                       calendar="2026-02-01~2026-07-10 合成校历", current=False)
        provision_offline_record(conn, term_id="OF-T0", record_id="of-past-1",
                                 version=1, teacher="OF-A", body="往期记录一稿")
        provision_offline_record(conn, term_id="OF-T0", record_id="of-past-1",
                                 version=2, teacher="OF-A", body="往期记录二稿")
        provision_offline_record(conn, term_id="OF-T0", record_id="of-past-2",
                                 version=1, teacher="OF-A", body="往期第二份")
        provision_offline_record(conn, term_id="OF-T0", record_id="of-past-b",
                                 version=1, teacher="OF-B", body="B的往期记录")
        provision_offline_attachment(conn, attachment_id="of-img-1",
                                     term_id="OF-T0", record_id="of-past-1",
                                     version=1, teacher="OF-A", mime="image/png",
                                     data=PNG, available=True)
        provision_offline_attachment(conn, attachment_id="of-img-2",
                                     term_id="OF-T0", record_id="of-past-1",
                                     version=2, teacher="OF-A", mime="image/png",
                                     data=PNG, available=False)
        provision_offline_attachment(conn, attachment_id="of-img-b",
                                     term_id="OF-T0", record_id="of-past-b",
                                     version=1, teacher="OF-B", mime="image/png",
                                     data=PNG, available=True)
        provision_offline_attachment(conn, attachment_id="of-img-cur",
                                     term_id="OF-T1", record_id=plan_a,
                                     version=1, teacher="OF-A", mime="image/jpeg",
                                     data=JPG, available=True)
    return {"engine": engine, "app": app, "pw_a": pw_a, "pw_b": pw_b,
            "pw_nt": pw_nt, "plan_a": plan_a}


def test_manifest_current_and_past_terms(campus):
    engine, app = campus["engine"], campus["app"]
    seat = client(app)
    try:
        auth = sign_in(seat, "OF-A", campus["pw_a"], _pairing(engine))
        assert auth["identity"]["class_id"] == "OF101"
        manifest = seat.get("/api/web/offline/manifest")
        assert manifest.status_code == 200
        body = manifest.json()
        assert set(body) == {"manifest_id", "term_id", "current_term_id",
                             "terms", "config", "records", "attachments"}
        assert len(body["manifest_id"]) == 64
        assert body["manifest_id"] == body["manifest_id"].lower()
        assert body["term_id"] == "OF-T1"
        assert body["current_term_id"] == "OF-T1"
        assert body["terms"] == [{"term_id": "OF-T0", "name": "2026春"},
                                 {"term_id": "OF-T1", "name": "2026秋"}]
        assert body["config"]["class_id"] == auth["identity"]["class_id"]
        assert body["config"]["term_name"] == "2026秋"
        assert body["config"]["calendar"] == "2026-09-01~2027-01-31 合成校历"
        records = body["records"]
        assert [(r["record_id"], r["version"]) for r in records] == [
            (campus["plan_a"], 1), (campus["plan_a"], 2), (campus["plan_a"], 3)]
        for row, raw in zip(records, ("初稿", "修订", "基准")):
            assert row["content_fp"] == hashlib.sha256(
                raw.encode("utf-8")).hexdigest()
            assert row["size"] == len(raw.encode("utf-8"))
        attach = body["attachments"]
        assert attach == [{
            "attachment_id": "of-img-cur", "record_id": campus["plan_a"],
            "version": 1, "mime": "image/jpeg", "size": len(JPG),
            "sha256": hashlib.sha256(JPG).hexdigest(), "available": True}]
        again = seat.get("/api/web/offline/manifest").json()
        assert again["manifest_id"] == body["manifest_id"]
        past = seat.get("/api/web/offline/manifest?term_id=OF-T0")
        assert past.status_code == 200
        past_body = past.json()
        assert past_body["term_id"] == "OF-T0"
        assert past_body["current_term_id"] == "OF-T1"
        assert past_body["config"]["term_name"] == "2026春"
        assert past_body["config"]["calendar"] == "2026-02-01~2026-07-10 合成校历"
        assert [(r["record_id"], r["version"]) for r in past_body["records"]] == [
            ("of-past-1", 1), ("of-past-1", 2), ("of-past-2", 1)]
        by_key = {(a["attachment_id"], a["available"])
                  for a in past_body["attachments"]}
        assert by_key == {("of-img-1", True), ("of-img-2", False)}
        assert past_body["manifest_id"] != body["manifest_id"]
        assert seat.get("/api/web/offline/manifest?term_id=NO-TERM").status_code == 404
        seat.post("/api/web/logout")
        assert seat.get("/api/web/offline/manifest").status_code == 403
    finally:
        seat.close()
    with client(app) as anonymous:
        assert anonymous.get("/api/web/offline/manifest").status_code == 401


def test_record_and_attachment_downloads_verify_digest_and_ownership(campus):
    engine, app = campus["engine"], campus["app"]
    plan = campus["plan_a"]
    seat_a = client(app)
    seat_b = client(app)
    try:
        sign_in(seat_a, "OF-A", campus["pw_a"], _pairing(engine))
        sign_in(seat_b, "OF-B", campus["pw_b"], _pairing(engine))
        cur = seat_a.get("/api/web/offline/records/%s/versions/1" % plan)
        assert cur.status_code == 200
        body = cur.json()
        assert set(body) == {"record_id", "version", "body",
                             "content_fp", "size"}
        assert body["record_id"] == plan and body["version"] == 1
        assert body["body"] == "初稿"
        assert body["content_fp"] == hashlib.sha256(
            "初稿".encode("utf-8")).hexdigest()
        assert body["size"] == len("初稿".encode("utf-8"))
        past = seat_a.get("/api/web/offline/records/of-past-1/versions/2")
        assert past.status_code == 200
        assert past.json()["body"] == "往期记录二稿"
        assert seat_a.get(
            "/api/web/offline/records/of-past-1/versions/9").status_code == 404
        assert seat_a.get(
            "/api/web/offline/records/of.missing/versions/1").status_code == 422
        # B neither owns A's past record nor A's current plan record.
        other = seat_b.get("/api/web/offline/records/of-past-1/versions/1")
        assert other.status_code == 403
        assert other.json()["error"]["code"] == "PERMISSION_DENIED"
        assert "往期记录" not in other.text
        foreign_plan = seat_b.get(
            "/api/web/offline/records/%s/versions/1" % plan)
        assert foreign_plan.status_code == 403
        assert "初稿" not in foreign_plan.text
        own_b = seat_b.get("/api/web/offline/records/of-past-b/versions/1")
        assert own_b.status_code == 200
        assert own_b.json()["body"] == "B的往期记录"
        img = seat_a.get("/api/web/offline/attachments/of-img-1")
        assert img.status_code == 200
        ib = img.json()
        assert set(ib) == {"attachment_id", "record_id", "version", "mime",
                           "size", "sha256", "available", "data_b64"}
        assert ib["attachment_id"] == "of-img-1"
        assert ib["record_id"] == "of-past-1" and ib["version"] == 1
        assert ib["mime"] == "image/png" and ib["size"] == len(PNG)
        assert ib["sha256"] == hashlib.sha256(PNG).hexdigest()
        assert ib["available"] is True
        assert base64.b64decode(ib["data_b64"]) == PNG
        missing = seat_a.get("/api/web/offline/attachments/of-img-2")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "ATTACHMENT_MISSING"
        cur_img = seat_a.get("/api/web/offline/attachments/of-img-cur")
        assert cur_img.status_code == 200
        assert cur_img.json()["mime"] == "image/jpeg"
        assert base64.b64decode(cur_img.json()["data_b64"]) == JPG
        # another teacher's attachment is refused without data
        denied = seat_b.get("/api/web/offline/attachments/of-img-1")
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "PERMISSION_DENIED"
        assert "data_b64" not in denied.json()
        assert seat_b.get(
            "/api/web/offline/attachments/of-img-b").status_code == 200
        assert seat_b.get(
            "/api/web/offline/attachments/of-img-missing").status_code == 404
        assert seat_b.get(
            "/api/web/offline/attachments/of.img.bad").status_code == 422
    finally:
        seat_a.close()
        seat_b.close()
    with client(app) as anonymous:
        assert anonymous.get(
            "/api/web/offline/records/%s/versions/1" % plan).status_code == 401
        assert anonymous.get(
            "/api/web/offline/attachments/of-img-1").status_code == 401


def test_verification_window_fields_and_interval_validation(campus):
    engine, app = campus["engine"], campus["app"]
    seat = client(app)
    try:
        auth = sign_in(seat, "OF-A", campus["pw_a"], _pairing(engine))
        for field in ("verified_at", "verify_interval_ms", "verify_due_at"):
            assert type(auth[field]) is int
        assert auth["verify_interval_ms"] == 1800000
        assert auth["verify_due_at"] == min(
            auth["verified_at"] + auth["verify_interval_ms"],
            auth["expires_at"])
        assert auth["verify_due_at"] <= auth["expires_at"]
        session = seat.get("/api/web/session").json()
        assert session["verify_interval_ms"] == 1800000
        assert session["verify_due_at"] == min(
            session["verified_at"] + 1800000, session["expires_at"])
        assert session["expires_at"] == auth["expires_at"]
    finally:
        seat.close()
    master = secrets.token_bytes(32)
    short = create_app(engine=engine, master_key=master, origin=ORIGIN,
                       isolated=True, verify_interval_ms=60000)
    with client(short) as seat2:
        auth2 = sign_in(seat2, "OF-A", campus["pw_a"], _pairing(engine))
        assert auth2["verify_interval_ms"] == 60000
        assert auth2["verify_due_at"] == min(
            auth2["verified_at"] + 60000, auth2["expires_at"])
        ses = seat2.get("/api/web/session").json()
        assert ses["verify_interval_ms"] == 60000
        assert ses["verify_due_at"] == min(
            ses["verified_at"] + 60000, ses["expires_at"])
    for bad in (0, -1, True, "60000"):
        with pytest.raises(ValueError):
            create_app(engine=engine, master_key=master, origin=ORIGIN,
                       isolated=True, verify_interval_ms=bad)


def test_manifest_without_term_is_safely_not_ready(campus):
    engine, app = campus["engine"], campus["app"]
    seat = client(app)
    try:
        sign_in(seat, "OF-NT", campus["pw_nt"], _pairing(engine))
        manifest = seat.get("/api/web/offline/manifest")
        assert manifest.status_code == 404
        assert manifest.json()["error"]["code"] == "TERM_NOT_FOUND"
    finally:
        seat.close()
