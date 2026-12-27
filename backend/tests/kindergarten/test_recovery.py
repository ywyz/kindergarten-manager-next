"""Requires a fresh, pre-authorized MySQL 8.4 database. No reset/drop."""
import base64
import hmac
import os
from pathlib import Path
import secrets

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.kindergarten.app import create_app
from app.kindergarten.db import check_engine
from app.kindergarten.security import provision_device, provision_person

ORIGIN = "http://127.0.0.1:39126"


@pytest.fixture(scope="session")
def garden(request):
    if hasattr(request.session, "_p26_garden"):
        yield request.session._p26_garden
        return
    value = os.environ.get("KGM_P26_TEST_URL")
    if not value:
        pytest.skip("isolated P2.6 MySQL target not supplied")
    url = make_url(value)
    if url.drivername != "mysql+pymysql" or url.host not in ("127.0.0.1", "localhost"):
        pytest.fail("isolated MySQL loopback required")
    engine = create_engine(url, hide_parameters=True, isolation_level="READ COMMITTED")
    try:
        check_engine(engine)
        assert not inspect(engine).get_table_names() and not inspect(engine).get_view_names()
        base = Path(__file__).resolve().parents[2] / "migrations_kindergarten/mysql"
        with engine.begin() as conn:
            for name in ("0001_initial.sql", "0002_kindergarten_identity.sql"):
                sql = base / name
                for statement in sql.read_text(encoding="utf-8").split(";"):
                    if statement.strip():
                        conn.exec_driver_sql(statement)
        master = secrets.token_bytes(32)
        app = create_app(engine=engine, master_key=master, origin=ORIGIN, isolated=True)
        request.session._p26_garden = (engine, app)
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


def grant(browser, auth, action="authorize", **extra):
    return browser.post("/api/web/recovery/" + action, json={
        "slot": auth["slot"], "key_version": auth["key_version"], **extra})


def test_factory_fails_closed():
    with pytest.raises(ValueError):
        create_app(engine=None, master_key=secrets.token_bytes(32), origin=ORIGIN)


def test_strict_device_login_and_cold_recovery(garden):
    engine, app = garden
    password = secrets.token_urlsafe()
    teacher = "教师冷开"
    with engine.begin() as conn:
        provision_person(conn, teacher, password, profile_id="PCOLD")
        pairing = provision_device(conn, "WCOLD")

    def sign(page, action, code="", secret=None):
        response = page.post("/api/web/device/challenge", json=dict(
            key_id=kid, action=action, teacher=teacher, pairing=code))
        assert response.status_code == 200
        nonce = response.json()["nonce"]
        signature = hmac.digest(secret or material, ("p26-proof-v1:"+nonce).encode(), "sha256")
        return dict(key_id=kid, nonce=nonce, signature=signature.hex())

    def signin(page, signature, code="", pwd=password):
        return page.post("/api/web/login", json=dict(teacher=teacher, password=pwd,
                         pairing=code, device_signature=signature))

    with client(app) as first:
        issued = first.post("/api/web/device/new", json={}).json()
        kid = issued["key_id"]
        material = base64.b64decode(issued["material"], validate=True)
        registration = sign(first, "login", pairing)
        initial = signin(first, registration, pairing)
        assert initial.status_code == 200
        original = initial.json()
        assert original["device_key_id"] == kid and original["identity"]["session_generation"] == 7
        first.headers["X-KG-Page"] = original["guard"]
        assert grant(first, original).status_code == 403
        signed = sign(first, "authorize")
        result = grant(first, original, teacher=teacher, device_signature=signed)
        assert result.status_code == 200
        old_key = result.json()["key_b64"]
        assert grant(first, original, teacher=teacher, device_signature=signed).status_code == 403
        # A valid transport cookie cannot downgrade an enrolled device.
        assert first.post("/api/web/login", json=dict(teacher=teacher, password=password)).status_code == 403
    with client(app) as cold:
        assert cold.get("/api/web/session").status_code == 401
        assert signin(cold, registration, pairing).status_code == 403
        bad = sign(cold, "login", secret=secrets.token_bytes(32))
        assert signin(cold, bad).status_code == 403
        wrong = sign(cold, "login")
        assert signin(cold, wrong, pwd="incorrect").status_code == 403
        assert signin(cold, wrong).status_code == 403
        expired = sign(cold, "login")
        with engine.begin() as conn:
            conn.execute(text("UPDATE kg_challenge SET deadline=0"))
        assert signin(cold, expired).status_code == 403
        answer = signin(cold, sign(cold, "login"))
        assert answer.status_code == 200
        fresh = answer.json()
        assert fresh["identity"]["session_generation"] == 8 and fresh["slot"] == original["slot"]
        cold.headers["X-KG-Page"] = fresh["guard"]
        response = grant(cold, fresh, teacher=teacher, device_signature=sign(cold, "authorize"),
                         source_generation=7)
        assert response.status_code == 200 and response.json()["key_b64"] == old_key
        with engine.begin() as conn:
            conn.execute(text("UPDATE kg_device SET active=0 WHERE device='WCOLD'"))
        assert cold.get("/api/web/session").status_code == 403
        assert signin(cold, sign(cold, "login")).status_code == 403


def test_relogin_original_device_rotation_and_revocation(garden):
    engine, app = garden
    password = secrets.token_urlsafe()
    with engine.begin() as conn:
        provision_person(conn, "A", password)
        provision_person(conn, "B", password, profile_id="PB")
        pairing = provision_device(conn)
        other = provision_device(conn, "W2")
    with client(app) as page, client(app) as foreign:
        first = sign_in(page, "A", password, pairing)
        assert first["identity"]["session_generation"] == 7
        old = grant(page, first).json()
        assert old["source_generations"] == [7]
        assert foreign.post("/api/web/login", json={
            "teacher": "A", "password": password, "pairing": pairing}).status_code == 403
        different = sign_in(foreign, "A", password, other)
        assert different["slot"] != first["slot"]
        assert grant(foreign, first).status_code == 409
        assert page.post("/api/web/logout").status_code == 200
        assert grant(page, first).status_code == 403
        second = sign_in(page, "A", password)
        assert second["identity"]["session_generation"] == 8
        assert grant(page, second, source_generation=7).json()["key_b64"] == old["key_b64"]
        assert grant(page, second, source_generation=6).status_code == 403
        assert page.post("/api/web/logout", headers={"X-KG-Page": first["guard"]}).status_code == 403
        rotating = grant(page, second, "rotate").json()
        assert rotating["old_key_b64"] == old["key_b64"]
        assert rotating["key_b64"] != old["key_b64"]
        assert grant(page, second).status_code == 409
        assert grant(page, rotating, "confirm", rotation_id="wrong").status_code == 409
        assert "old_key_b64" in grant(page, rotating).json()
        assert grant(page, rotating, "confirm", rotation_id=rotating["rotation_id"]).status_code == 200
        assert "old_key_b64" not in grant(page, rotating).json()
        switched = sign_in(page, "B", password)
        assert switched["slot"] != first["slot"]
        assert grant(page, first).status_code == 409
        with engine.begin() as conn:
            conn.execute(text("UPDATE kg_person SET active=0 WHERE teacher='B'"))
            conn.execute(text("UPDATE kg_device SET active=0 WHERE device='W2'"))
        assert grant(page, switched).status_code == 403
        assert foreign.get("/api/web/session").status_code == 403
        with engine.begin() as conn:
            conn.execute(text("UPDATE kg_session SET expires_at=0 WHERE slot=:s"),
                         {"s": switched["slot"]})
            conn.execute(text("UPDATE kg_person SET active=1 WHERE teacher='B'"))
        assert page.get("/api/web/session").status_code == 401
        assert page.post("/api/web/login", json={}, headers={"Origin": "https://invalid"}).status_code == 403

