"""P3.3 permission matrix for the kindergarten service.

Executable server-side decisions over synthetic objects: personal kinds
are owner-only, shared content is same-garden same-class active members
only, the admin has no default personal-content right, and the designated
checker reads only actively submitted daily/weekly snapshots.  Every
decision uses the authenticated session (never client-supplied identity,
role or ownership) and the live class relation; leaving a class,
deactivation and old tickets refuse with zero writes.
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
from app.kindergarten.permissions import (grant_inspector, provision_inspector,
                                          provision_submission)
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
        return provision_device(conn, "DEVPERM-" + secrets.token_hex(4))


def _login(app, engine, account, secret):
    seat = client(app)
    auth = sign_in(seat, account, secret, _pairing(engine))
    return seat, auth


@pytest.fixture(scope="module")
def roles(garden_c):
    engine, app = garden_c
    admin_password = secrets.token_urlsafe(24)
    admin2_password = secrets.token_urlsafe(24)
    insp_password = secrets.token_urlsafe(24)
    with engine.begin() as conn:
        provision_class(conn, "P101", "P101班", site="PA1", kindergarten="甲园")
        provision_class(conn, "P102", "P102班", site="PA1", kindergarten="甲园")
        provision_class(conn, "P201", "P201班", site="PB1", kindergarten="乙园")
        provision_person(conn, "P-A", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P101", profile_id="PPA")
        provision_person(conn, "P-B", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P101", profile_id="PPB")
        provision_person(conn, "P-C", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P102", profile_id="PPC")
        provision_person(conn, "P-D", secrets.token_urlsafe(24), site="PB1",
                         kindergarten="乙园", class_id="P201", profile_id="PPD")
        for teacher in ("P-A", "P-B", "P-C", "P-D"):
            reserve_teacher(conn, teacher)
        provision_admin(conn, "admin-PERM", admin_password, site="PA1",
                        kindergarten="甲园")
        provision_admin(conn, "admin-PERM2", admin2_password, site="PB1",
                        kindergarten="乙园")
        provision_inspector(conn, "insp-1", insp_password, site="PA1",
                            kindergarten="甲园")
        grant_inspector(conn, "insp-1", teacher="P-A", kind="daily")
        grant_inspector(conn, "insp-1", teacher="P-A", kind="weekly")
        provision_submission(conn, "sub-A-daily", teacher="P-A", kind="daily",
                             version=1, body="A的日计划提交快照")
        provision_submission(conn, "sub-A-week", teacher="P-A", kind="weekly",
                             version=1, body="A的周计划提交快照")
        provision_submission(conn, "sub-B-daily", teacher="P-B", kind="daily",
                             version=1, body="B的日计划提交快照")
    accounts = {}
    plan = {
        "A": ("PA1", "甲园", "P-A", "P101", "admin-PERM", admin_password),
        "B": ("PA1", "甲园", "P-B", "P101", "admin-PERM", admin_password),
        "C": ("PA1", "甲园", "P-C", "P102", "admin-PERM", admin_password),
        "D": ("PB1", "乙园", "P-D", "P201", "admin-PERM2", admin2_password),
    }
    for key, (site, garden, teacher, class_id, admin, admin_pw) in plan.items():
        account = "acct-perm-%s-%s" % (key.lower(), secrets.token_hex(6))
        secret = secrets.token_urlsafe(24)
        with client(app) as page:
            created = page.post("/api/web/register", json=dict(
                site=site, kindergarten=garden, account=account,
                display_name="权限样例-" + key, password=secret)).json()
            page.post("/api/kind/login", json=dict(admin_id=admin,
                                                   password=admin_pw))
            assert page.post(
                "/api/kind/admin/registrations/%s" % created["account_id"],
                json=dict(decision="approve", teacher=teacher)
            ).status_code == 200
            assert page.post("/api/web/me/class", json=dict(
                account=account, password=secret,
                class_id=class_id)).status_code == 200
        accounts[key] = {
            "account": account, "secret": secret,
            "account_id": created["account_id"], "teacher": teacher,
            "class_id": class_id, "site": site, "kindergarten": garden,
        }
    return {"engine": engine, "app": app, "accounts": accounts,
            "admin_password": admin_password,
            "admin2_password": admin2_password,
            "insp_password": insp_password}


def test_personal_objects_owner_only(roles):
    engine, app, accounts = roles["engine"], roles["app"], roles["accounts"]
    a, b = accounts["A"], accounts["B"]
    seat_a, auth_a = _login(app, engine, a["account"], a["secret"])
    seat_b, auth_b = _login(app, engine, b["account"], b["secret"])
    try:
        assert auth_a["identity"]["teacher"] == "P-A"
        assert auth_b["identity"]["teacher"] == "P-B"
        kinds = ("record", "history", "attachment", "receipt", "task", "export")
        for kind in kinds:
            written = seat_a.post(
                "/api/web/perm/objects/pa-%s-1" % kind,
                json={"kind": kind, "body": "A的%s" % kind})
            assert written.status_code == 200, written.text
            view = seat_a.get("/api/web/perm/objects/pa-%s-1" % kind)
            assert view.status_code == 200
            row = view.json()
            assert row["body"] == "A的%s" % kind
            assert row["version"] == 1
            assert len(row["content_fp"]) == 64
            # another teacher is refused with no body leakage
            denied = seat_b.get("/api/web/perm/objects/pa-%s-1" % kind)
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "PERMISSION_DENIED"
            assert "A的%s" % kind not in denied.text
            blocked = seat_b.post(
                "/api/web/perm/objects/pa-%s-1" % kind,
                json={"kind": kind, "body": "越权改稿"})
            assert blocked.status_code == 403
            export_denied = seat_b.post(
                "/api/web/perm/objects/pa-%s-1/export" % kind)
            assert export_denied.status_code == 403
        own_export = seat_a.post("/api/web/perm/objects/pa-record-1/export")
        assert own_export.status_code == 200
        assert own_export.json()["exported"] is True
        assert seat_b.get("/api/web/perm/objects/pa-missing-1").status_code == 404
        with engine.begin() as conn:
            body = conn.execute(text(
                "SELECT body FROM kg_object WHERE object_id='pa-record-1'")).scalar()
        assert body == "A的record"
        # no session at all
        with client(app) as anonymous:
            assert anonymous.get(
                "/api/web/perm/objects/pa-record-1").status_code == 401
    finally:
        seat_a.close()
        seat_b.close()


def test_shared_content_same_class_only(roles):
    engine, app, accounts = roles["engine"], roles["app"], roles["accounts"]
    a, b, c, d = (accounts["A"], accounts["B"], accounts["C"], accounts["D"])
    seats = {key: _login(app, engine, accounts[key]["account"],
                         accounts[key]["secret"])
             for key in ("A", "B", "C", "D")}
    try:
        seat_a = seats["A"][0]
        made = seat_a.post("/api/web/perm/shared/ps-item-1",
                           json={"body": "同班共享周内容"})
        assert made.status_code == 200
        assert made.json()["class_id"] == "P101"
        # B is a same-garden same-class member: read and write allowed.
        assert seats["B"][0].get("/api/web/perm/shared/ps-item-1").status_code == 200
        updated = seats["B"][0].post("/api/web/perm/shared/ps-item-1",
                                     json={"body": "B补充的共享内容"})
        assert updated.status_code == 200 and updated.json()["version"] == 2
        assert seat_a.get("/api/web/perm/shared/ps-item-1").json()["body"] == \
            "B补充的共享内容"
        # C is the same garden, other class: refused read and write.
        assert seats["C"][0].get("/api/web/perm/shared/ps-item-1").status_code == 403
        assert seats["C"][0].post("/api/web/perm/shared/ps-item-1",
                                  json={"body": "跨班改稿"}).status_code == 403
        # D is another garden: refused.
        assert seats["D"][0].get("/api/web/perm/shared/ps-item-1").status_code == 403
        assert seats["D"][0].post("/api/web/perm/shared/ps-item-1",
                                  json={"body": "异园改稿"}).status_code == 403
        assert seat_a.get("/api/web/perm/shared/ps-missing-1").status_code == 404
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT version, body FROM kg_shared_item "
                "WHERE item_id='ps-item-1'")).first()
        assert row == (2, "B补充的共享内容")
    finally:
        for seat, _ in seats.values():
            seat.close()


def test_admin_has_no_default_personal_rights(roles):
    engine, app = roles["engine"], roles["app"]
    with client(app) as admin:
        login = admin.post("/api/kind/login", json=dict(
            admin_id="admin-PERM", password=roles["admin_password"]))
        assert login.status_code == 200
        denied = admin.get("/api/kind/admin/personal/pa-record-1")
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "ADMIN_NO_PERSONAL_ACCESS"
        assert admin.get("/api/web/perm/objects/pa-record-1").status_code == 401
        assert admin.get("/api/web/inspect/submissions/sub-A-daily").status_code == 401
        assert admin.get("/api/web/offline/manifest").status_code == 401
        assert admin.post("/api/web/ops/clear-local", json={
            "request_id": "op-admin-1", "scope": "local"}).status_code == 401
    with client(app) as nobody:
        refused = nobody.get("/api/kind/admin/personal/pa-record-1")
        assert refused.status_code == 401
        assert refused.json()["error"]["code"] == "ADMIN_REQUIRED"


def test_designated_inspector_reads_only_submitted_snapshots(roles):
    app = roles["app"]
    with client(app) as checker:
        assert checker.post("/api/web/inspector/login", json=dict(
            inspector_id="insp-1", password="wrong")).status_code == 401
        login = checker.post("/api/web/inspector/login", json=dict(
            inspector_id="insp-1", password=roles["insp_password"]))
        assert login.status_code == 200
        daily = checker.get("/api/web/inspect/submissions/sub-A-daily")
        assert daily.status_code == 200
        assert daily.json()["body"] == "A的日计划提交快照"
        weekly = checker.get("/api/web/inspect/submissions/sub-A-week")
        assert weekly.status_code == 200
        assert weekly.json()["body"] == "A的周计划提交快照"
        other = checker.get("/api/web/inspect/submissions/sub-B-daily")
        assert other.status_code == 403
        scope = checker.get("/api/web/inspect/objects/pa-record-1")
        assert scope.status_code == 403
        assert scope.json()["error"]["code"] == "INSPECTOR_SCOPE"
        assert checker.post("/api/web/inspect/submissions/sub-A-daily",
                            json={"body": "改快照"}).status_code == 405
        assert checker.get("/api/web/offline/manifest").status_code == 401
        assert checker.get("/api/web/perm/objects/pa-record-1").status_code == 401


def _enrol(app, engine, admin_id, admin_password, site, garden, teacher,
           class_id):
    account = "acct-ops-" + secrets.token_hex(6)
    secret = secrets.token_urlsafe(24)
    with client(app) as page:
        created = page.post("/api/web/register", json=dict(
            site=site, kindergarten=garden, account=account,
            display_name="独立样例-" + teacher, password=secret)).json()
        page.post("/api/kind/login", json=dict(admin_id=admin_id,
                                               password=admin_password))
        assert page.post(
            "/api/kind/admin/registrations/%s" % created["account_id"],
            json=dict(decision="approve", teacher=teacher)).status_code == 200
        assert page.post("/api/web/me/class", json=dict(
            account=account, password=secret,
            class_id=class_id)).status_code == 200
    return account, secret, created["account_id"]


def test_leave_and_deactivation_refuse_with_zero_writes(roles):
    engine, app = roles["engine"], roles["app"]
    with engine.begin() as conn:
        provision_person(conn, "P-LV1", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P102",
                         profile_id="PPL1")
        provision_person(conn, "P-LV2", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P102",
                         profile_id="PPL2")
        reserve_teacher(conn, "P-LV1")
        reserve_teacher(conn, "P-LV2")
    lv1 = _enrol(app, engine, "admin-PERM", roles["admin_password"],
                 "PA1", "甲园", "P-LV1", "P102")
    lv2 = _enrol(app, engine, "admin-PERM", roles["admin_password"],
                 "PA1", "甲园", "P-LV2", "P102")
    seat1, _ = _login(app, engine, lv1[0], lv1[1])
    seat2, _ = _login(app, engine, lv2[0], lv2[1])
    try:
        assert seat1.post("/api/web/perm/objects/plv1-task-1", json={
            "kind": "task", "body": "LV1私密任务"}).status_code == 200
        assert seat2.post("/api/web/perm/objects/plv2-task-1", json={
            "kind": "task", "body": "LV2私密任务"}).status_code == 200
        with engine.begin() as conn:
            before_obj = conn.execute(
                text("SELECT COUNT(*) FROM kg_object")).scalar()
            before_shared = conn.execute(
                text("SELECT COUNT(*) FROM kg_shared_item")).scalar()
            removed = conn.execute(text(
                "DELETE FROM kg_membership WHERE account=:a"), {"a": lv1[0]})
            assert removed.rowcount == 1
        assert seat1.get("/api/web/session").status_code == 403
        assert seat1.get("/api/web/perm/objects/plv1-task-1").status_code == 403
        assert seat1.post("/api/web/perm/objects/plv1-task-1", json={
            "kind": "task", "body": "离班改稿"}).status_code == 403
        assert seat1.get("/api/web/perm/shared/ps-any-1").status_code == 403
        assert seat1.post("/api/web/perm/shared/ps-any-1", json={
            "body": "离班改稿"}).status_code == 403
        assert seat1.get("/api/web/offline/manifest").status_code == 403
        with client(app) as admin:
            admin.post("/api/kind/login", json=dict(
                admin_id="admin-PERM", password=roles["admin_password"]))
            out = admin.post(
                "/api/kind/admin/accounts/%s/deactivate" % lv2[2],
                json={})
            assert out.status_code == 200
        assert seat2.get("/api/web/session").status_code == 403
        assert seat2.get("/api/web/perm/objects/plv2-task-1").status_code == 403
        assert seat2.post("/api/web/perm/objects/plv2-late", json={
            "kind": "task", "body": "迟到写"}).status_code == 403
        assert seat2.get("/api/web/offline/manifest").status_code == 403
        with client(app) as retry:
            assert retry.post("/api/web/login", json=dict(
                teacher=lv1[0], password=lv1[1],
                pairing=secrets.token_urlsafe(32))).status_code == 403
            assert retry.post("/api/web/login", json=dict(
                teacher=lv2[0], password=lv2[1],
                pairing=secrets.token_urlsafe(32))).status_code == 403
        with engine.begin() as conn:
            after_obj = conn.execute(
                text("SELECT COUNT(*) FROM kg_object")).scalar()
            after_shared = conn.execute(
                text("SELECT COUNT(*) FROM kg_shared_item")).scalar()
            late = conn.execute(text(
                "SELECT COUNT(*) FROM kg_object "
                "WHERE object_id='plv2-late'")).scalar()
            body1 = conn.execute(text(
                "SELECT body FROM kg_object "
                "WHERE object_id='plv1-task-1'")).scalar()
        assert after_obj == before_obj
        assert after_shared == before_shared
        assert late == 0
        assert body1 == "LV1私密任务"
    finally:
        seat1.close()
        seat2.close()


def test_inspector_subject_drift_refuses(roles):
    engine, app = roles["engine"], roles["app"]
    insp_password = secrets.token_urlsafe(24)
    with engine.begin() as conn:
        provision_person(conn, "P-DR1", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P102",
                         profile_id="PDR1")
        provision_person(conn, "P-DR2", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P102",
                         profile_id="PDR2")
        provision_person(conn, "P-DR3", secrets.token_urlsafe(24), site="PA1",
                         kindergarten="甲园", class_id="P102",
                         profile_id="PDR3")
        reserve_teacher(conn, "P-DR2")
        reserve_teacher(conn, "P-DR3")
        provision_inspector(conn, "insp-dr", insp_password, site="PA1",
                            kindergarten="甲园")
        grant_inspector(conn, "insp-dr", teacher="P-DR1", kind="daily")
        grant_inspector(conn, "insp-dr", teacher="P-DR2", kind="daily")
        grant_inspector(conn, "insp-dr", teacher="P-DR3", kind="daily")
        provision_submission(conn, "sub-dr-1", teacher="P-DR1", kind="daily",
                             version=1, body="DR1日计划快照")
        provision_submission(conn, "sub-dr-2", teacher="P-DR2", kind="daily",
                             version=1, body="DR2日计划快照")
        provision_submission(conn, "sub-dr-3", teacher="P-DR3", kind="daily",
                             version=1, body="DR3日计划快照")
        provision_submission(conn, "sub-dr-1w", teacher="P-DR1", kind="weekly",
                             version=1, body="DR1周计划快照")
    dr2 = _enrol(app, engine, "admin-PERM", roles["admin_password"],
                 "PA1", "甲园", "P-DR2", "P102")
    dr3 = _enrol(app, engine, "admin-PERM", roles["admin_password"],
                 "PA1", "甲园", "P-DR3", "P102")
    with client(app) as checker:
        assert checker.post("/api/web/inspector/login", json=dict(
            inspector_id="insp-dr", password=insp_password)).status_code == 200
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-1").status_code == 200
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-1w").status_code == 403
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-2").status_code == 200
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-3").status_code == 200
        # Garden drift: subject moved to another garden refuses, then ok.
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_person SET site='PA9' WHERE teacher='P-DR1'"))
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-1").status_code == 403
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_person SET site='PA1' WHERE teacher='P-DR1'"))
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-1").status_code == 200
        # Invalid teacher refuses, then ok.
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_person SET active=0 WHERE teacher='P-DR1'"))
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-1").status_code == 403
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_person SET active=1 WHERE teacher='P-DR1'"))
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-1").status_code == 200
        # Deactivated account refuses the checker.
        with client(app) as admin:
            admin.post("/api/kind/login", json=dict(
                admin_id="admin-PERM", password=roles["admin_password"]))
            assert admin.post(
                "/api/kind/admin/accounts/%s/deactivate" % dr2[2],
                json={}).status_code == 200
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-2").status_code == 403
        # Exited class membership refuses: no preset class fallback.
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM kg_membership WHERE account=:a"),
                         {"a": dr3[0]})
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-3").status_code == 403
        # Still read-only and immutable.
        assert checker.post("/api/web/inspect/submissions/sub-dr-1",
                            json={"body": "改稿"}).status_code == 405
        # Inactive inspector loses the session check.
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_inspector SET active=0 "
                "WHERE inspector_id='insp-dr'"))
        assert checker.get(
            "/api/web/inspect/submissions/sub-dr-1").status_code == 401


def test_separated_operation_receipts_and_exit_binding(roles):
    engine, app, accounts = roles["engine"], roles["app"], roles["accounts"]
    a, d = accounts["A"], accounts["D"]
    seat, auth = _login(app, engine, a["account"], a["secret"])
    try:
        assert auth["identity"]["profile_id"] == "PPA"
        with engine.begin() as conn:
            receipts_before = conn.execute(text(
                "SELECT COUNT(*) FROM kg_action_receipt")).scalar()
        # clear-local is never authorized by the garden service: explicit
        # 403 refusal, zero writes, no receipt and no authorization field.
        rid_local = "op-cl-" + secrets.token_hex(6)
        refused = seat.post("/api/web/ops/clear-local", json={
            "request_id": rid_local, "scope": "local"})
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == \
            "LOCAL_CLEAR_NOT_SERVER_AUTHORIZED"
        assert "authorized" not in refused.json()
        assert seat.get("/api/web/ops/%s" % rid_local).status_code == 404
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM kg_action_receipt "
                "WHERE request_id=:r"), {"r": rid_local}).scalar() == 0
            assert conn.execute(text(
                "SELECT COUNT(*) FROM kg_action_receipt")).scalar() == receipts_before
        # online-delete needs the exact self-scoped explicit confirmation.
        rid_online = "op-on-" + secrets.token_hex(6)
        assert seat.post("/api/web/ops/online-delete", json={
            "request_id": rid_online, "scope": "local",
            "profile_id": "PPA", "confirm": True}).status_code == 422
        assert seat.post("/api/web/ops/online-delete", json={
            "request_id": rid_online, "scope": "online",
            "profile_id": "PPA"}).status_code == 422
        assert seat.post("/api/web/ops/online-delete", json={
            "request_id": rid_online, "scope": "online",
            "profile_id": "PPA", "confirm": False}).status_code == 422
        foreign = seat.post("/api/web/ops/online-delete", json={
            "request_id": rid_online, "scope": "online",
            "profile_id": "PPB", "confirm": True})
        assert foreign.status_code == 403
        assert foreign.json()["error"]["code"] == "PERMISSION_DENIED"
        assert seat.post("/api/web/ops/online-delete", json={
            "request_id": rid_online, "scope": "online",
            "profile_id": "PPA", "confirm": True,
            "subject": "P-B"}).status_code == 422
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM kg_action_receipt "
                "WHERE request_id=:r"), {"r": rid_online}).scalar() == 0
        payload = {"request_id": rid_online, "scope": "online",
                   "profile_id": "PPA", "confirm": True}
        online = seat.post("/api/web/ops/online-delete", json=payload)
        assert online.status_code == 200
        ob = online.json()
        assert ob["action"] == "online_delete" and ob["scope"] == "online"
        assert ob["subject"] == "P-A"
        assert ob["authorized"] is True and ob["completed"] is False
        assert ob["replayed"] is False
        assert "revoke_sessions" in ob["detail"]
        assert "block_old_queue" in ob["detail"]
        assert "keep_colleagues_shared_history" in ob["detail"]
        assert "sessions_pending=" in ob["detail"]
        again = seat.post("/api/web/ops/online-delete", json=payload)
        assert again.status_code == 200 and again.json()["replayed"] is True
        assert again.json()["authorized"] is True
        assert again.json()["completed"] is False
        # Nothing was actually deleted or cleared.
        with engine.begin() as conn:
            status = conn.execute(text(
                "SELECT status FROM kg_account WHERE account=:a"),
                {"a": a["account"]}).scalar()
            member = conn.execute(text(
                "SELECT class_id FROM kg_membership WHERE account=:a"),
                {"a": a["account"]}).scalar()
            stored = conn.execute(text(
                "SELECT action, authorized, completed FROM kg_action_receipt "
                "WHERE request_id=:r"), {"r": rid_online}).first()
        assert status == "active" and member == "P101"
        assert stored == ("online_delete", 1, 0)
        # Another device of the same teacher can read it back read-only;
        # another teacher cannot.
        seat_a2, _ = _login(app, engine, a["account"], a["secret"])
        try:
            look = seat_a2.get("/api/web/ops/%s" % rid_online)
            assert look.status_code == 200
            assert look.json()["action"] == "online_delete"
            assert look.json()["replayed"] is False
        finally:
            seat_a2.close()
        seat_d, _ = _login(app, engine, d["account"], d["secret"])
        try:
            assert seat_d.get("/api/web/ops/%s" % rid_online).status_code == 403
        finally:
            seat_d.close()
        # No body and {} keep the frozen logout response exactly.
        seat_plain, _ = _login(app, engine, a["account"], a["secret"])
        try:
            plain = seat_plain.post("/api/web/logout")
            assert plain.status_code == 200
            assert plain.json() == {"revoked": True}
        finally:
            seat_plain.close()
        seat_empty, _ = _login(app, engine, a["account"], a["secret"])
        try:
            empty = seat_empty.post("/api/web/logout", json={})
            assert empty.status_code == 200
            assert empty.json() == {"revoked": True}
        finally:
            seat_empty.close()
        # Explicit request_id: one completed receipt bound to this exact
        # session and device.
        seat_out, _ = _login(app, engine, a["account"], a["secret"])
        rid_logout = "op-lo-" + secrets.token_hex(6)
        try:
            out = seat_out.post("/api/web/logout",
                                json={"request_id": rid_logout})
            assert out.status_code == 200
            payload_out = out.json()
            assert payload_out["revoked"] is True
            rc = payload_out["receipt"]
            assert set(rc) == {"request_id", "action", "subject", "scope",
                               "content_fp", "authorized", "completed",
                               "detail", "at", "replayed"}
            assert rc["action"] == "logout" and rc["scope"] == "session"
            assert rc["authorized"] is True and rc["completed"] is True
            assert rc["replayed"] is False
            assert rc["content_fp"] != ob["content_fp"]
            text_out = out.text
            assert "kg_session" not in text_out and "guard" not in text_out
            assert "kg_device" not in text_out
            assert seat_out.get("/api/web/session").status_code == 403
            # Re-login on the SAME original device and reuse the same id:
            # conflict, and the new login is NOT logged out.
            relogin = sign_in(seat_out, a["account"], a["secret"])
            assert relogin["identity"]["teacher"] == "P-A"
            reuse_same = seat_out.post("/api/web/logout",
                                       json={"request_id": rid_logout})
            assert reuse_same.status_code == 409
            assert reuse_same.json()["error"]["code"] == "RECEIPT_CONFLICT"
            assert seat_out.get("/api/web/session").status_code == 200
            # Another device (W2) reusing the same id: conflict, its own
            # session stays valid and it can still read the receipt.
            seat_w2, _ = _login(app, engine, a["account"], a["secret"])
            try:
                reuse_w2 = seat_w2.post("/api/web/logout",
                                        json={"request_id": rid_logout})
                assert reuse_w2.status_code == 409
                assert seat_w2.get("/api/web/session").status_code == 200
                hist = seat_w2.get("/api/web/ops/%s" % rid_logout)
                assert hist.status_code == 200
                assert hist.json()["action"] == "logout"
                assert hist.json()["completed"] is True
                mixed = seat_w2.post("/api/web/ops/online-delete", json={
                    "request_id": rid_logout, "scope": "online",
                    "profile_id": "PPA", "confirm": True})
                assert mixed.status_code == 409
                assert mixed.json()["error"]["code"] == "RECEIPT_CONFLICT"
            finally:
                seat_w2.close()
        finally:
            seat_out.close()
    finally:
        seat.close()
