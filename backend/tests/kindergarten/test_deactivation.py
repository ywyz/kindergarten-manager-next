"""P3.4 multi-device sessions, deactivation and races.  The module
provisions its own preset teachers, classes and admins into the shared
garden (0001+0002); deactivation never touches devices, so another
teacher can still sign in on the same device afterwards.  Terminal
state is read from MySQL."""
import secrets
import threading

import pytest
from sqlalchemy import text

from app.kindergarten.identity import (provision_admin,
                                       provision_class, reserve_teacher)
from app.kindergarten.security import provision_device, provision_person
from test_recovery import client, garden, sign_in


@pytest.fixture(scope="module")
def office(garden):
    engine, app = garden
    password = secrets.token_urlsafe(24)
    with engine.begin() as conn:
        provision_person(conn, "DEA", password, profile_id="PDEA")
        provision_person(conn, "DEB", password, profile_id="PDEB")
        provision_person(conn, "DED", password, site="S2",
                         kindergarten="乙园", profile_id="PDED")
        provision_person(conn, "DEE", password, profile_id="PDEE")
        provision_person(conn, "DEF", password, profile_id="PDEF")
        provision_class(conn, "301", "301班", site="S1",
                        kindergarten="甲园")
        provision_class(conn, "401", "401班", site="S2",
                        kindergarten="乙园")
        provision_admin(conn, "admin-DE1", password, site="S1",
                        kindergarten="甲园")
        provision_admin(conn, "admin-DE2", password, site="S2",
                        kindergarten="乙园")
        reserve_teacher(conn, "DEA")
        reserve_teacher(conn, "DED")
        reserve_teacher(conn, "DEE")
        reserve_teacher(conn, "DEF")
    return engine, app, password


def _admin_login(page, admin_id, password):
    answer = page.post("/api/kind/login",
                       json=dict(admin_id=admin_id, password=password))
    assert answer.status_code == 200


def _register(page, site="S1", garden="甲园", teacher=None,
              admin=None, admin_password=None, class_id=None):
    account = "acct-" + secrets.token_hex(8)
    secret = secrets.token_urlsafe(24)
    created = page.post("/api/web/register", json=dict(
        site=site, kindergarten=garden, account=account,
        display_name="DE样例-" + account, password=secret)).json()
    assert created["status"] == "pending"
    if teacher:
        _admin_login(page, admin, admin_password)
        page.post("/api/kind/admin/registrations/%s"
                  % created["account_id"],
                  json=dict(decision="approve", teacher=teacher))
        page.post("/api/web/me/class", json=dict(
            account=account, password=secret, class_id=class_id))
    return account, secret, created["account_id"]


def _pairing(engine, name):
    with engine.begin() as conn:
        return provision_device(conn, name)


def test_w1_logout_deactivation_and_shared_device(office):
    engine, app, password = office
    with client(app) as page:
        account, secret, account_id = _register(
            page, teacher="DEA", admin="admin-DE1",
            admin_password=password, class_id="301")
        d_account, d_secret, d_id = _register(
            page, site="S2", garden="乙园", teacher="DED",
            admin="admin-DE2", admin_password=password, class_id="401")
        w1name = "DEV-" + secrets.token_hex(4)
        w2name = "DEV-" + secrets.token_hex(4)
        webname = "DEV-" + secrets.token_hex(4)
        w1 = _pairing(engine, w1name)
        w2 = _pairing(engine, w2name)
        web = _pairing(engine, webname)
        w1page, w2page, webpage = client(app), client(app), client(app)
        sign_in(w1page, account, secret, w1)
        second = sign_in(w2page, account, secret, w2)
        sign_in(webpage, account, secret, web)
        plan_id = second["plan_id"]
        assert w1page.post("/api/web/logout").status_code == 200
        assert w2page.get("/api/web/session").status_code == 200
        assert webpage.get("/api/web/session").status_code == 200
        token2 = w2page.cookies.get("kg_session")
        proof2 = w2page.cookies.get("kg_device")
        guard2 = second["guard"]
        # B shares the second device through its own preset row.
        b_session = sign_in(w2page, "DEB", password)
        assert b_session["identity"]["teacher"] == "DEB"
        assert b_session["identity"]["device"] == w2name
        proof_b = w2page.cookies.get("kg_device")
        # The second-garden admin must not touch this account.
        with client(app) as foreign:
            _admin_login(foreign, "admin-DE2", password)
            denied = foreign.post(
                "/api/kind/admin/accounts/%s/deactivate" % account_id,
                json={})
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "ADMIN_SCOPE"
        with engine.begin() as conn:
            before_versions = conn.execute(text(
                "SELECT COUNT(*) FROM kg_version WHERE plan_id=:p"),
                {"p": plan_id}).scalar()
        _admin_login(page, "admin-DE1", password)
        done = page.post(
            "/api/kind/admin/accounts/%s/deactivate" % account_id,
            json={})
        assert done.status_code == 200
        body = done.json()
        assert body["status"] == "disabled"
        assert body["revoked_sessions"] == 2
        # The old W2 ticket can neither read nor write any more.
        stale = client(app)
        stale.cookies.set("kg_session", token2)
        stale.cookies.set("kg_device", proof2)
        stale.headers["X-KG-Page"] = guard2
        assert stale.get("/api/web/session").status_code == 403
        late = stale.post("/api/web/daily-plans/versions", json=dict(
            plan_id=plan_id, identity={"teacher": "DEA"}, key_version=1,
            op_no="LATE1", baseline=3, body="迟到稿",
            content_fp="0" * 64))
        assert late.status_code == 403
        # A reconnect on any device must re-verify and fail closed.
        retry = client(app)
        blocked = retry.post("/api/web/login", json=dict(
            teacher=account, password=secret,
            pairing=secrets.token_urlsafe(32)))
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "PERSON_DISABLED"
        # The device is untouched: DEB signs in again on the same W2
        # using the proof the device rotated to.
        deb_page = client(app)
        deb_page.cookies.set("kg_device", proof_b)
        again = sign_in(deb_page, "DEB", password)
        assert again["identity"]["teacher"] == "DEB"
        assert again["identity"]["device"] == w2name
        # The second garden is untouched: DED logs in and reads.
        with client(app) as dpage:
            d4 = _pairing(engine, "DEV-" + secrets.token_hex(4))
            d4auth = sign_in(dpage, d_account, d_secret, d4)
            assert d4auth["identity"]["teacher"] == "DED"
            assert dpage.get("/api/web/session").status_code == 200
        # Terminal MySQL state: account disabled, every session of the
        # stable teacher revoked, no device deactivated, plan versions
        # unchanged and the deactivation audited once.
        with engine.begin() as conn:
            assert conn.execute(text("SELECT status FROM kg_account "
                                     "WHERE account=:a"),
                                {"a": account}).scalar() == "disabled"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM kg_session WHERE revoked=1 "
                "AND slot IN (SELECT slot FROM kg_scope "
                "WHERE teacher='DEA')")).scalar() == 3
            for name in (w1name, w2name, webname):
                assert conn.execute(text("SELECT active FROM kg_device "
                                          "WHERE device=:d"),
                                    {"d": name}).scalar() == 1
            assert conn.execute(text(
                "SELECT COUNT(*) FROM kg_version WHERE plan_id=:p"),
                {"p": plan_id}).scalar() == before_versions
            assert conn.execute(text(
                "SELECT COUNT(*) FROM kg_audit WHERE action='deactivate' "
                "AND subject=:a"), {"a": account}).scalar() == 1


def test_repeated_deactivation_explicit(office):
    engine, app, password = office
    with client(app) as page:
        account, secret, account_id = _register(
            page, teacher="DEE", admin="admin-DE1",
            admin_password=password, class_id="301")
        path = "/api/kind/admin/accounts/%s/deactivate" % account_id
        _admin_login(page, "admin-DE1", password)
        assert page.post(path, json={}).json() == {
            "status": "disabled", "revoked_sessions": 0}
        repeat = page.post(path, json={})
        assert repeat.status_code == 409
        assert repeat.json()["error"]["code"] == "STATE_CONFLICT"
        blocked = client(app).post("/api/web/login", json=dict(
            teacher=account, password=secret,
            pairing=secrets.token_urlsafe(32)))
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "PERSON_DISABLED"


def test_deactivation_login_race_terminal_state(office):
    engine, app, password = office
    with client(app) as page:
        account, secret, account_id = _register(
            page, teacher="DEF", admin="admin-DE1",
            admin_password=password, class_id="301")
        pairing = _pairing(engine, "DEV-" + secrets.token_hex(4))
        outcomes, errors = [], []
        barrier = threading.Barrier(2)

        def deactivate():
            barrier.wait()
            own = client(app)
            try:
                _admin_login(own, "admin-DE1", password)
                answer = own.post(
                    "/api/kind/admin/accounts/%s/deactivate" % account_id,
                    json={})
                outcomes.append(("deactivate", answer.status_code))
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                own.close()

        def enter():
            barrier.wait()
            own = client(app)
            try:
                answer = own.post("/api/web/login", json=dict(
                    teacher=account, password=secret, pairing=pairing))
                outcomes.append(("login", answer.status_code))
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                own.close()
        threads = [threading.Thread(target=deactivate),
                   threading.Thread(target=enter)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not errors
        assert dict(outcomes)["deactivate"] == 200
        assert dict(outcomes)["login"] in (200, 403)
        # Terminal state under either interleaving: the account is
        # disabled and no live session of the stable teacher survives.
        with engine.begin() as conn:
            assert conn.execute(text("SELECT status FROM kg_account "
                                     "WHERE account=:a"),
                                {"a": account}).scalar() == "disabled"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM kg_session WHERE revoked=0 "
                "AND slot IN (SELECT slot FROM kg_scope "
                "WHERE teacher='DEF')")).scalar() == 0
