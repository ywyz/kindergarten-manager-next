"""P3.2 registration, audit and class selection.  The module provisions
its own unique preset teachers, classes and admins into the shared
garden (0001+0002), so every test runs independently and reruns never
collide.  Terminal assertions read MySQL."""
import secrets
import threading

import pytest
from sqlalchemy import text

from app.kindergarten.identity import (provision_admin, provision_class,
                                       reserve_teacher)
from app.kindergarten.security import (provision_device,
                                       provision_person)
from test_recovery import client, garden, sign_in


@pytest.fixture(scope="module")
def kindergartens(garden):
    engine, app = garden
    password = secrets.token_urlsafe(24)
    with engine.begin() as conn:
        provision_person(conn, "IDA", password, site="ID-S1",
                         profile_id="PIDA")
        provision_person(conn, "IDB", password, site="ID-S1",
                         profile_id="PIDB")
        provision_person(conn, "IDC", password, site="ID-S1",
                         profile_id="PIDC")
        provision_class(conn, "101", "101班", site="ID-S1",
                        kindergarten="甲园")
        provision_class(conn, "102", "102班", site="ID-S1",
                        kindergarten="甲园")
        provision_admin(conn, "admin-ID1", password, site="ID-S1",
                        kindergarten="甲园")
        provision_admin(conn, "admin-ID2", password, site="ID-S2",
                        kindergarten="乙园")
        reserve_teacher(conn, "IDA")
        reserve_teacher(conn, "IDB")
        reserve_teacher(conn, "IDC")
    return engine, app, password


def _pairing(engine, name):
    with engine.begin() as conn:
        return provision_device(conn, name)


def _admin(page, admin_id, password):
    answer = page.post("/api/kind/login",
                       json=dict(admin_id=admin_id, password=password))
    assert answer.status_code == 200


def _register(page, site="ID-S1", garden="甲园", **extra):
    account = "acct-" + secrets.token_hex(8)
    data = dict(site=site, kindergarten=garden, account=account,
                display_name="ID样例-" + account,
                password=secrets.token_urlsafe(24))
    answer = page.post("/api/web/register", json={**data, **extra})
    assert answer.status_code == 201, answer.text
    return account, data["password"], answer.json()


def test_registration_rules_and_garden_scope(kindergartens):
    engine, app, password = kindergartens
    with client(app) as page:
        account, secret, created = _register(page)
        assert created["status"] == "pending"
        assert set(created) == {"account_id", "status"}
        duplicate = page.post("/api/web/register", json=dict(
            site="ID-S1", kindergarten="甲园", account=account,
            display_name="again", password=secrets.token_urlsafe(24)))
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "ACCOUNT_EXISTS"
        clash = page.post("/api/web/register", json=dict(
            site="ID-S1", kindergarten="甲园", account="IDA",
            display_name="x", password=secrets.token_urlsafe(24)))
        assert clash.status_code == 409
        unknown = page.post("/api/web/register", json=dict(
            site="S9", kindergarten="丙园", account="acct-nogarden",
            display_name="x", password=secrets.token_urlsafe(24)))
        assert unknown.status_code == 404
        extra = page.post("/api/web/register", json=dict(
            site="ID-S1", kindergarten="甲园", account="acct-extra",
            display_name="x", password=secrets.token_urlsafe(24),
            teacher="IDA"))
        assert extra.status_code == 422
        blank = page.post("/api/web/register", json=dict(
            site="ID-S1", kindergarten="甲园", account="  ",
            display_name="x", password=secrets.token_urlsafe(24)))
        assert blank.status_code == 422
        state = page.post("/api/web/me/status",
                          json=dict(account=account, password=secret)).json()
        assert state["status"] == "pending" and state["classes"] == []


def test_reject_reopen_approve_and_selection(kindergartens):
    engine, app, password = kindergartens
    with client(app) as page:
        account, secret, created = _register(page)
        path = "/api/kind/admin/registrations/%s" % created["account_id"]
        assert page.post(path, json=dict(decision="approve",
                                  teacher="IDA")).status_code == 401
        _admin(page, "admin-ID2", password)
        denied = page.post(path, json=dict(decision="approve",
                                           teacher="IDA"))
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "ADMIN_SCOPE"
        _admin(page, "admin-ID1", password)
        carried = page.post(path, json=dict(decision="reject",
                                            teacher="IDA"))
        assert carried.status_code == 422
        rejected = page.post(path, json=dict(decision="reject"))
        assert rejected.json() == {"status": "rejected"}
        carried_reopen = page.post(path, json=dict(decision="reopen",
                                                   teacher="IDA"))
        assert carried_reopen.status_code == 422
        reopened = page.post(path, json=dict(decision="reopen"))
        assert reopened.json() == {"status": "pending"}
        assert page.post(path, json=dict(decision="reopen")
                         ).status_code == 409
        approved = page.post(path, json=dict(decision="approve",
                                             teacher="IDA"))
        assert approved.json() == {"status": "approved"}
        directory = page.post("/api/web/me/status",
                              json=dict(account=account,
                                        password=secret)).json()
        assert directory["status"] == "approved"
        assert directory["teacher"] == "IDA"
        assert {c["class_id"] for c in directory["classes"]} == {
            "101", "102"}
        # A cross-garden class is refused while the account is approved
        # and has not selected yet.
        assert page.post("/api/web/me/class", json=dict(
            account=account, password=secret,
            class_id="201")).status_code == 404
        selected = page.post("/api/web/me/class", json=dict(
            account=account, password=secret, class_id="101"))
        assert selected.json() == {"status": "active",
                                   "teacher": "IDA", "class_id": "101"}
        assert page.post("/api/web/me/class", json=dict(
            account=account, password=secret,
            class_id="101")).status_code == 200
        assert page.post("/api/web/me/class", json=dict(
            account=account, password=secret,
            class_id="102")).status_code == 409
        pairing = _pairing(engine, "DEVIDA")
        auth = sign_in(page, account, secret, pairing)
        assert auth["identity"]["teacher"] == "IDA"
        assert auth["account"] == account
        assert auth["identity"]["class_id"] == "101"
        assert auth["identity"]["profile_id"] == "PIDA"
        assert page.get("/api/web/session").json()["account"] == account
        with engine.begin() as conn:
            rows = conn.execute(text(
                "SELECT class_id FROM kg_membership WHERE account=:a"),
                {"a": account}).scalar()
            assert rows == "101"
            audit = conn.execute(text(
                "SELECT action FROM kg_audit WHERE subject=:s "
                "ORDER BY id"), {"s": account}).scalars().all()
            assert audit == ["reject", "reopen", "approve", "select"]


def test_reselect_updates_identity_only(kindergartens):
    engine, app, password = kindergartens
    with client(app) as page:
        account, secret, created = _register(page)
        _admin(page, "admin-ID1", password)
        claim = page.post("/api/kind/admin/registrations/%s"
                          % created["account_id"],
                          json=dict(decision="approve", teacher="IDC"))
        assert claim.json() == {"status": "approved"}
        assert page.post("/api/web/me/class", json=dict(
            account=account, password=secret,
            class_id="102")).json() == {"status": "active",
                                         "teacher": "IDC",
                                         "class_id": "102"}
        pairing = _pairing(engine, "DEVIDC")
        auth = sign_in(page, account, secret, pairing)
        assert auth["identity"]["class_id"] == "102"
        session = page.get("/api/web/session").json()
        assert session["identity"]["class_id"] == "102"
        fresh = sign_in(client(app), account, secret,
                        _pairing(engine, "DEVIDC2"))
        assert fresh["identity"]["class_id"] == "102"
        with engine.begin() as conn:
            person_class = conn.execute(text(
                "SELECT class_id FROM kg_person WHERE teacher='IDC'")).scalar()
            versions = conn.execute(text(
                "SELECT COUNT(*) FROM kg_version WHERE plan_id=("
                "SELECT plan_id FROM kg_person WHERE teacher='IDC')")).scalar()
        assert person_class == "101"
        assert versions == 3


def test_login_gates_and_status_codes(kindergartens):
    engine, app, password = kindergartens
    with client(app) as page:
        pending, pending_secret, _ = _register(page)
        blocked = page.post("/api/web/login", json=dict(
            teacher=pending, password=pending_secret,
            pairing=secrets.token_urlsafe(32)))
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "REVIEW_REQUIRED"
        approved, approved_secret, _ = _register(page)
        with engine.begin() as conn:
            conn.execute(text("UPDATE kg_account SET status='approved' "
                              "WHERE account=:a"), {"a": approved})
        class_first = page.post("/api/web/login", json=dict(
            teacher=approved, password=approved_secret,
            pairing=secrets.token_urlsafe(32)))
        assert class_first.status_code == 403
        assert class_first.json()["error"]["code"] == "CLASS_REQUIRED"
        profile, profile_secret, _ = _register(page)
        with engine.begin() as conn:
            conn.execute(text("UPDATE kg_account SET status='active' "
                              "WHERE account=:a"), {"a": profile})
        profile_gate = page.post("/api/web/login", json=dict(
            teacher=profile, password=profile_secret,
            pairing=secrets.token_urlsafe(32)))
        assert profile_gate.status_code == 403
        assert profile_gate.json()["error"]["code"] == "PROFILE_REQUIRED"
        wrong = page.post("/api/web/login", json=dict(
            teacher=pending, password="wrong-password",
            pairing=secrets.token_urlsafe(32)))
        assert wrong.status_code == 401


def test_same_teacher_cannot_be_claimed_twice(kindergartens):
    engine, app, password = kindergartens
    with client(app) as page:
        first, secret, created = _register(page)
        second, _, second_created = _register(page)
        _admin(page, "admin-ID1", password)
        path = "/api/kind/admin/registrations/%s"
        claim = page.post(path % created["account_id"],
                          json=dict(decision="approve", teacher="IDB"))
        assert claim.json() == {"status": "approved"}
        grabbed = page.post(path % second_created["account_id"],
                            json=dict(decision="approve",
                                      teacher="IDB"))
        assert grabbed.status_code == 409
        assert grabbed.json()["error"]["code"] == "TEACHER_CLAIMED"


def test_concurrent_selection_single_membership(kindergartens):
    engine, app, password = kindergartens
    with client(app) as page:
        account, secret, created = _register(page)
        _admin(page, "admin-ID1", password)
        # Approve without a teacher: an unlinked profile still selects a
        # class and stays a standalone identity with no body access.
        assert page.post("/api/kind/admin/registrations/%s"
                         % created["account_id"],
                         json=dict(decision="approve")).json() == {
            "status": "approved"}
        results, errors = [], []
        barrier = threading.Barrier(2)

        def select():
            barrier.wait()
            own = client(app)
            try:
                answer = own.post("/api/web/me/class", json=dict(
                    account=account, password=secret, class_id="101"))
                results.append(answer.status_code)
                if answer.status_code == 200:
                    results.append(answer.json())
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                own.close()

        threads = [threading.Thread(target=select) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not errors
        assert results.count(200) == 2
        picks = [r for r in results if isinstance(r, dict)]
        assert picks[0] == picks[1]
        assert picks[0] == {"status": "active", "class_id": "101"}
        with engine.begin() as conn:
            rows = conn.execute(text(
                "SELECT teacher, class_id FROM kg_membership "
                "WHERE account=:a"), {"a": account}).all()
        assert rows == [(None, "101")]
