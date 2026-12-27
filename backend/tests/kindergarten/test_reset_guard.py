"""P3.5 kindergarten-side guard: a linked account lives only through its
own kg_membership row.

Removing that row after selecting class 101 (the same label as the frozen
preset class on kg_person) must immediately refuse the old ticket, the
session and every restricted request with 403 CLASS_REQUIRED — never fall
back to the preset teacher class 101.  The shared garden fixture installs
0001+0002+0003 into a fresh dedicated database (KGM_P26C_TEST_URL).
"""
import os
from pathlib import Path
import secrets

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.kindergarten.app import create_app
from app.kindergarten.db import check_engine
from app.kindergarten.identity import (provision_admin, provision_class,
                                       reserve_teacher)
from app.kindergarten.offline import provision_term
from app.kindergarten.security import provision_device, provision_person

ORIGIN = "http://127.0.0.1:39131"
MYSQL = Path(__file__).resolve().parents[2] / "migrations_kindergarten/mysql"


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
        return provision_device(conn, "DEVRG-" + secrets.token_hex(4))


def test_membership_removal_refuses_without_fallback(garden_c):
    engine, app = garden_c
    admin_password = secrets.token_urlsafe(24)
    account = "rg-" + secrets.token_hex(6)
    secret = secrets.token_urlsafe(24)
    with engine.begin() as conn:
        provision_person(conn, "RG-A", secrets.token_urlsafe(24),
                         site="RG1", kindergarten="重置园",
                         class_id="RG101", profile_id="PRG-A")
        provision_class(conn, "RG101", "重置101班", site="RG1",
                        kindergarten="重置园")
        provision_admin(conn, "admin-RG1", admin_password, site="RG1",
                        kindergarten="重置园")
        provision_term(conn, site="RG1", kindergarten="重置园",
                       term_id="RG-T1", name="2026秋",
                       calendar="2026-09-01~2027-01-31 合成校历", current=True)
        reserve_teacher(conn, "RG-A")
    with client(app) as page:
        created = page.post("/api/web/register", json=dict(
            site="RG1", kindergarten="重置园", account=account,
            display_name="重置样例", password=secret)).json()
        page.post("/api/kind/login", json=dict(admin_id="admin-RG1",
                                               password=admin_password))
        approved = page.post(
            "/api/kind/admin/registrations/%s" % created["account_id"],
            json=dict(decision="approve", teacher="RG-A"))
        assert approved.json() == {"status": "approved"}
        selected = page.post("/api/web/me/class", json=dict(
            account=account, password=secret, class_id="RG101"))
        assert selected.json() == {"status": "active", "teacher": "RG-A",
                                   "class_id": "RG101"}
    with client(app) as seat:
        auth = sign_in(seat, account, secret, _pairing(engine))
        assert auth["identity"]["teacher"] == "RG-A"
        assert auth["identity"]["class_id"] == "RG101"
        assert auth["account"] == account
        assert seat.get("/api/web/offline/manifest").status_code == 200
        wrote = seat.post("/api/web/perm/objects/rg-obj-1",
                          json={"kind": "record", "body": "本人的记录"})
        assert wrote.status_code == 200
        assert seat.get("/api/web/perm/objects/rg-obj-1").status_code == 200
        with engine.begin() as conn:
            removed = conn.execute(text(
                "DELETE FROM kg_membership WHERE account=:a"), {"a": account})
            assert removed.rowcount == 1
        refused = seat.get("/api/web/session")
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "CLASS_REQUIRED"
        assert seat.get("/api/web/session").status_code == 403
        assert seat.get("/api/web/offline/manifest").status_code == 403
        assert seat.get("/api/web/perm/objects/rg-obj-1").status_code == 403
        assert seat.post("/api/web/perm/objects/rg-obj-1",
                         json={"kind": "record", "body": "改稿"}).status_code == 403
        assert seat.get("/api/web/perm/shared/rg-sh-0").status_code == 403
        assert seat.post("/api/web/daily-plans/versions", json={}).status_code == 403
    with client(app) as retry:
        relogin = retry.post("/api/web/login", json=dict(
            teacher=account, password=secret,
            pairing=secrets.token_urlsafe(32)))
        assert relogin.status_code == 403
        assert relogin.json()["error"]["code"] == "CLASS_REQUIRED"
    with engine.begin() as conn:
        person = conn.execute(text(
            "SELECT class_id FROM kg_person WHERE teacher='RG-A'")).scalar()
        status = conn.execute(text(
            "SELECT status FROM kg_account WHERE account=:a"),
            {"a": account}).scalar()
        body = conn.execute(text(
            "SELECT body FROM kg_object WHERE object_id='rg-obj-1'")).scalar()
        versions = conn.execute(text(
            "SELECT COUNT(*) FROM kg_version WHERE plan_id=("
            "SELECT plan_id FROM kg_person WHERE teacher='RG-A')")).scalar()
    assert person == "RG101"
    assert status == "active"
    assert body == "本人的记录"
    assert versions == 3
