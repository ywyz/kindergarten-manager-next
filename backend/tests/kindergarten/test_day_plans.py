"""P3d-01 personal online daily records on a fresh dedicated MySQL 8.4
database (KGM_P26D_TEST_URL) with 0001..0004 installed.

Covers the CONTRACT.txt personal routes: server-generated plan ids, strict
payload fields, op receipts and replay, baseline conflicts, immutable
history, the work_day bridge (new route and old daily-plans/versions both
maintain kg_version + kg_person.head + change stream + receipts), synthetic
delete markers on new dates only, and real transaction races.
"""
import hashlib
import os
from pathlib import Path
import secrets
import threading

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.kindergarten.app import create_app
from app.kindergarten.db import check_engine
from app.kindergarten.plan_records import (EMPTY_FP, mark_deleted,
                                           provision_personal)
from app.kindergarten.security import provision_device, provision_person

ORIGIN = "http://127.0.0.1:39141"
MYSQL = Path(__file__).resolve().parents[2] / "migrations_kindergarten/mysql"
RECEIPT_KEYS = {"schema", "status", "date", "plan_id", "version",
                "result_version", "baseline", "op_no", "content_fp",
                "position", "kind"}


def install_p3d(engine):
    with engine.begin() as conn:
        for name in ("0001_initial.sql", "0002_kindergarten_identity.sql",
                     "0003_offline.sql", "0004_online_records.sql"):
            for statement in (MYSQL / name).read_text(
                    encoding="utf-8").split(";"):
                if statement.strip():
                    conn.exec_driver_sql(statement)


@pytest.fixture(scope="session")
def garden_d(request):
    if hasattr(request.session, "_p26d_garden"):
        yield request.session._p26d_garden
        return
    value = os.environ.get("KGM_P26D_TEST_URL")
    if not value:
        pytest.skip("isolated P3d MySQL target not supplied")
    url = make_url(value)
    if url.drivername != "mysql+pymysql" or url.host not in ("127.0.0.1", "localhost"):
        pytest.fail("isolated MySQL loopback required")
    engine = create_engine(url, hide_parameters=True,
                           isolation_level="READ COMMITTED")
    try:
        check_engine(engine)
        assert not inspect(engine).get_table_names() and not inspect(engine).get_view_names()
        install_p3d(engine)
        master = secrets.token_bytes(32)
        app = create_app(engine=engine, master_key=master, origin=ORIGIN,
                         isolated=True, personal_enabled=True)
        request.session._p26d_garden = (engine, app)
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


def _pairing(engine, prefix="DEVP3D"):
    with engine.begin() as conn:
        return provision_device(conn, prefix + "-" + secrets.token_hex(4))


def _login(app, engine, teacher, password, prefix="DEVP3D"):
    seat = client(app)
    auth = sign_in(seat, teacher, password, _pairing(engine, prefix))
    return seat, auth


def _payload(auth, *, date, plan_id, baseline, op_no, body):
    return {"schema": 1, "identity": auth["identity"],
            "key_version": auth["key_version"], "date": date,
            "plan_id": plan_id, "baseline": baseline, "op_no": op_no,
            "body": body,
            "content_fp": hashlib.sha256(body.encode("utf-8")).hexdigest()}


@pytest.fixture(scope="module")
def people(garden_d):
    engine, app = garden_d
    creds = {}
    with engine.begin() as conn:
        for teacher, profile, class_id, site, garden, gen in (
            ("PD-A", "PDA", "PD101", "PD1", "P3园", 3),
            ("PD-B", "PDB", "PD101", "PD1", "P3园", 3),
            ("PD-C", "PDC", "PD102", "PD1", "P3园", 3),
            ("PD-D", "PDD", "PD201", "PD2", "P3乙园", 3),
            ("PD-S", "PDS", "PD101", "PD1", "P3园", 3),
            ("PD-E", "PDE", "PD101", "PD1", "P3园", 3),
            ("PD-H", "PDH", "PD101", "PD1", "P3园", 3),
            ("PD-CR", "PDCR", "PD101", "PD1", "P3园", 3),
            ("PD-BOOL", "PDBOOL", "PD101", "PD1", "P3园", 1),
        ):
            password = secrets.token_urlsafe(24)
            provision_person(conn, teacher, password, site=site,
                             kindergarten=garden, class_id=class_id,
                             profile_id=profile, editor_generation=gen)
            provision_personal(conn, teacher=teacher)
            creds[teacher] = password
    return {"engine": engine, "app": app, "passwords": creds}


def test_personal_schema_flag_and_disabled_compat(people):
    engine, app = people["engine"], people["app"]
    password = people["passwords"]["PD-D"]
    seat, auth = _login(app, engine, "PD-D", password)
    try:
        assert auth["personal_schema"] == 1
        session = seat.get("/api/web/session")
        assert session.status_code == 200
        assert session.json()["personal_schema"] == 1
    finally:
        seat.close()
    master = secrets.token_bytes(32)
    disabled = create_app(engine=engine, master_key=master, origin=ORIGIN,
                          isolated=True)
    with client(disabled) as old:
        legacy = sign_in(old, "PD-D", password, _pairing(engine, "DEVDIS"))
        assert "personal_schema" not in legacy
        assert "personal_schema" not in old.get("/api/web/session").json()
        created = old.post("/api/web/personal/daily/versions", json=_payload(
            legacy, date="2026-12-01", plan_id=None, baseline=0,
            op_no="DIS-1", body="关闭"))
        assert created.status_code == 404
        saved = old.post("/api/web/daily-plans/versions", json={
            "plan_id": legacy["plan_id"], "identity": legacy["identity"],
            "key_version": legacy["key_version"], "op_no": "DIS-OLD-1",
            "baseline": 3, "body": "未启用旧写",
            "content_fp": hashlib.sha256(
                "未启用旧写".encode("utf-8")).hexdigest()})
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 4
        with engine.begin() as conn:
            old_op = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_op WHERE teacher='PD-D' "
                "AND op_no='DIS-OLD-1'")).scalar()
            old_change = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_change c JOIN "
                "kg_personal_plan p ON p.plan_id=c.plan_id "
                "WHERE p.teacher='PD-D' AND c.op_no='DIS-OLD-1'")).scalar()
        assert old_op == 0 and old_change == 0
    for bad in (1, "yes", None):
        with pytest.raises(ValueError):
            create_app(engine=engine, master_key=master, origin=ORIGIN,
                       isolated=True, personal_enabled=bad)


def test_create_replay_and_no_double_head(people):
    engine, app = people["engine"], people["app"]
    seat_a, auth_a = _login(app, engine, "PD-A",
                           people["passwords"]["PD-A"])
    seat_b, auth_b = _login(app, engine, "PD-B",
                           people["passwords"]["PD-B"])
    try:
        date = "2026-10-20"
        made = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=date, plan_id=None, baseline=0, op_no="A-CR-1",
            body="A第一天计划"))
        assert made.status_code == 200, made.text
        r1 = made.json()
        assert set(r1) == RECEIPT_KEYS
        assert r1["schema"] == 1 and r1["status"] == "matched"
        assert r1["date"] == date and r1["kind"] == "upsert"
        assert len(r1["plan_id"]) == 32 and r1["plan_id"] == r1["plan_id"].lower()
        assert r1["version"] == 1 and r1["result_version"] == 1
        assert r1["baseline"] == 0 and r1["op_no"] == "A-CR-1"
        assert r1["content_fp"] == hashlib.sha256(
            "A第一天计划".encode("utf-8")).hexdigest()
        assert type(r1["position"]) is int and r1["position"] >= 1
        replay = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=date, plan_id=None, baseline=0, op_no="A-CR-1",
            body="A第一天计划"))
        assert replay.status_code == 200 and replay.json() == r1
        other_body = seat_a.post(
            "/api/web/personal/daily/versions", json=_payload(
                auth_a, date=date, plan_id=None, baseline=0, op_no="A-CR-1",
                body="A改稿"))
        assert other_body.status_code == 409
        assert other_body.json()["error"]["code"] == "OP_CONFLICT"
        other_date = seat_a.post(
            "/api/web/personal/daily/versions", json=_payload(
                auth_a, date="2026-10-21", plan_id=None, baseline=0,
                op_no="A-CR-1", body="A第一天计划"))
        assert other_date.status_code == 409
        assert other_date.json()["error"]["code"] == "OP_CONFLICT"
        second = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=date, plan_id=None, baseline=0, op_no="A-CR-2",
            body="再来一份"))
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "VERSION_CONFLICT"
        b_made = seat_b.post("/api/web/personal/daily/versions", json=_payload(
            auth_b, date=date, plan_id=None, baseline=0, op_no="B-CR-1",
            body="B同班同日计划"))
        assert b_made.status_code == 200, b_made.text
        rb = b_made.json()
        assert rb["plan_id"] != r1["plan_id"] and rb["version"] == 1
        # isolation: B cannot read A's plan or operation
        assert seat_b.get(
            "/api/web/personal/daily/%s/versions/1" % r1["plan_id"]
        ).status_code == 403
        assert seat_b.get("/api/web/personal/operations/A-CR-1").json() == {
            "schema": 1, "status": "unknown"}
        assert seat_b.get("/api/web/personal/daily/" + "0" * 32 +
                          "/versions/1").status_code == 404
        # the original work_day cannot get a second plan
        blocked = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=auth_a["identity"]["date"], plan_id=None, baseline=0,
            op_no="A-WD-NEW", body="工作日再来一份"))
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "VERSION_CONFLICT"
        # update advances head; stale baseline conflicts; history immutable
        upd = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=date, plan_id=r1["plan_id"], baseline=1,
            op_no="A-UPD-1", body="A第二版"))
        assert upd.status_code == 200, upd.text
        ru = upd.json()
        assert ru["version"] == 2 and ru["result_version"] == 2
        assert ru["baseline"] == 1
        stale = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=date, plan_id=r1["plan_id"], baseline=1,
            op_no="A-UPD-2", body="过时基准"))
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "VERSION_CONFLICT"
        old_v = seat_a.get(
            "/api/web/personal/daily/%s/versions/1" % r1["plan_id"])
        assert old_v.status_code == 200
        assert old_v.json()["body"] == "A第一天计划"
        assert set(old_v.json()) == RECEIPT_KEYS | {"body"}
        new_v = seat_a.get(
            "/api/web/personal/daily/%s/versions/2" % r1["plan_id"])
        assert new_v.json()["body"] == "A第二版"
        assert seat_a.get("/api/web/personal/operations/A-UPD-1").json() == ru
        with engine.begin() as conn:
            plans = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_plan WHERE teacher='PD-A' "
                "AND plan_date=:d"), {"d": date}).scalar()
            dangling = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_plan p LEFT JOIN "
                "kg_personal_version v ON v.plan_id=p.plan_id AND "
                "v.version=p.head WHERE p.is_work_day=0 AND v.plan_id IS NULL"
            )).scalar()
            legacy_dangling = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_plan p LEFT JOIN kg_version v "
                "ON v.plan_id=p.plan_id AND v.version=p.head WHERE "
                "p.is_work_day=1 AND v.plan_id IS NULL")).scalar()
        assert plans == 1
        assert dangling == 0
        assert legacy_dangling == 0
    finally:
        seat_a.close()
        seat_b.close()


def test_strict_payload_validation_and_auth(people):
    engine, app = people["engine"], people["app"]
    seat, auth = _login(app, engine, "PD-C", people["passwords"]["PD-C"])
    url = "/api/web/personal/daily/versions"
    try:
        good = _payload(auth, date="2026-10-22", plan_id=None, baseline=0,
                        op_no="C-VAL-1", body="校验")
        assert seat.post(url, json=good).status_code == 200
        assert seat.post(url, json=dict(good, extra=1)).status_code == 422
        missing = dict(good)
        missing.pop("content_fp")
        assert seat.post(url, json=missing).status_code == 422
        old_shape = {"plan_id": auth["plan_id"], "identity": auth["identity"],
                     "key_version": auth["key_version"], "op_no": "C-OLD",
                     "baseline": 3, "body": "旧格式",
                     "content_fp": hashlib.sha256(
                         "旧格式".encode("utf-8")).hexdigest()}
        assert seat.post(url, json=old_shape).status_code == 422
        mutations = [
            {"schema": 2}, {"schema": True},
            {"identity": dict(auth["identity"], session_generation=99)},
            {"key_version": auth["key_version"] + 1},
            {"key_version": True},
            {"date": "2026-02-30"}, {"date": "2026-2-3"}, {"date": 20261022},
            {"plan_id": "ABC"}, {"plan_id": "A" * 32},
            {"baseline": True}, {"baseline": -1}, {"baseline": 1},
            {"op_no": "-bad"}, {"op_no": "bad space"}, {"op_no": "x" * 33},
            {"body": ""}, {"body": "x" * 100001},
            {"content_fp": "0" * 64},
        ]
        for change in mutations:
            answer = seat.post(url, json={**good, **change})
            assert answer.status_code in (403, 409, 422), (change, answer.text)
        wrong_id = seat.post(url, json={**good, "identity": dict(
            auth["identity"], session_generation=99)})
        assert wrong_id.status_code == 403
        wrong_key = seat.post(url, json={**good, "key_version":
                                        auth["key_version"] + 1})
        assert wrong_key.status_code == 409
        assert wrong_key.json()["error"]["code"] == "GRANT_CHANGED"
        bad_fp = seat.post(url, json={**good, "content_fp": "0" * 64})
        assert bad_fp.status_code == 422
        assert bad_fp.json()["error"]["code"] == "INVALID_CONTENT"
        assert seat.get(
            "/api/web/personal/operations/bad%20op").status_code == 422
        assert seat.get("/api/web/personal/operations/C-NOT-USED").json() == {
            "schema": 1, "status": "unknown"}
        assert seat.get(
            "/api/web/personal/daily/badplan/versions/1").status_code == 422
        assert seat.get(
            "/api/web/personal/daily/%s/versions/0" % auth["plan_id"]
        ).status_code == 422
        with client(app) as anonymous:
            assert anonymous.post(url, json=good).status_code == 401
            assert anonymous.get(
                "/api/web/personal/operations/C-VAL-1").status_code == 401
            assert anonymous.get("/api/web/personal/changes").status_code == 401
    finally:
        seat.close()


def test_work_day_bridge_with_old_daily_plans(people):
    engine, app = people["engine"], people["app"]
    seat, auth = _login(app, engine, "PD-B", people["passwords"]["PD-B"])
    plan = auth["plan_id"]
    try:
        assert auth["identity"]["date"] == "2026-10-19" and auth["head"] == 3
        out = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date="2026-10-19", plan_id=plan, baseline=3,
            op_no="B-WD-1", body="B工作日新版"))
        assert out.status_code == 200, out.text
        r4 = out.json()
        assert r4["plan_id"] == plan and r4["version"] == 4
        with engine.begin() as conn:
            head = conn.execute(text(
                "SELECT head FROM kg_person WHERE teacher='PD-B'")).scalar()
            plan_head = conn.execute(text(
                "SELECT head, deleted FROM kg_personal_plan "
                "WHERE plan_id=:p"), {"p": plan}).fetchone()
            ver = conn.execute(text(
                "SELECT body, op_no FROM kg_version WHERE plan_id=:p "
                "AND version=4"), {"p": plan}).fetchone()
        assert int(head) == 4 and tuple(plan_head) == (4, 0)
        assert tuple(ver) == ("B工作日新版", "B-WD-1")
        old_read = seat.get("/api/web/daily-plans/%s/versions/4" % plan)
        assert old_read.status_code == 200
        assert old_read.json()["body"] == "B工作日新版"
        old_lookup = seat.get("/api/web/pending-operations/B-WD-1")
        assert old_lookup.json()["status"] == "matched"
        assert seat.get("/api/web/personal/operations/B-WD-1").json() == r4
        old_payload = {"plan_id": plan, "identity": auth["identity"],
                       "key_version": auth["key_version"], "op_no": "B-OLD-1",
                       "baseline": 4, "body": "B旧路径新版",
                       "content_fp": hashlib.sha256(
                           "B旧路径新版".encode("utf-8")).hexdigest()}
        old_saved = seat.post("/api/web/daily-plans/versions", json=old_payload)
        assert old_saved.status_code == 200, old_saved.text
        legacy = old_saved.json()
        assert "schema" not in legacy
        assert legacy["version"] == legacy["result_version"] == 5
        assert legacy["status"] == "matched"
        with engine.begin() as conn:
            head = conn.execute(text(
                "SELECT head FROM kg_person WHERE teacher='PD-B'")).scalar()
            plan_head = conn.execute(text(
                "SELECT head FROM kg_personal_plan WHERE plan_id=:p"),
                {"p": plan}).scalar()
            ops = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_op WHERE teacher='PD-B' "
                "AND op_no='B-OLD-1'")).scalar()
            chg = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_change WHERE plan_id=:p "
                "AND version=5"), {"p": plan}).scalar()
        assert int(head) == 5 and int(plan_head) == 5
        assert ops == 1 and chg == 1
        got = seat.get("/api/web/personal/operations/B-OLD-1")
        assert got.status_code == 200 and got.json()["kind"] == "upsert"
        assert got.json()["version"] == 5
        # a historical preset op number is not a successful new-route create
        with engine.begin() as conn:
            facts_before = (
                conn.execute(text(
                    "SELECT head FROM kg_person WHERE teacher='PD-B'"
                )).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_version WHERE plan_id=:p"),
                    {"p": plan}).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_change "
                    "WHERE plan_id=:p"), {"p": plan}).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_op "
                    "WHERE teacher='PD-B'")).scalar(),
            )
        seed = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date="2026-10-19", plan_id=None, baseline=0,
            op_no="seed1", body="初稿"))
        assert seed.status_code == 409, seed.text
        assert seed.json()["error"]["code"] == "OP_CONFLICT"
        seed_conflict = seat.post(
            "/api/web/personal/daily/versions", json=_payload(
                auth, date="2026-10-19", plan_id=None, baseline=0,
                op_no="seed1", body="改写的旧号"))
        assert seed_conflict.status_code == 409
        assert seed_conflict.json()["error"]["code"] == "OP_CONFLICT"
        with engine.begin() as conn:
            facts_after = (
                conn.execute(text(
                    "SELECT head FROM kg_person WHERE teacher='PD-B'"
                )).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_version WHERE plan_id=:p"),
                    {"p": plan}).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_change "
                    "WHERE plan_id=:p"), {"p": plan}).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_op "
                    "WHERE teacher='PD-B'")).scalar(),
            )
        assert facts_after == facts_before
        original = seat.get("/api/web/personal/operations/seed1")
        assert original.status_code == 200
        ro = original.json()
        assert ro["plan_id"] == plan and ro["version"] == 1
        assert ro["result_version"] == 1 and ro["baseline"] == 0
        assert ro["op_no"] == "seed1" and ro["kind"] == "upsert"
        # a new-date op number cannot be reused by the old save path
        new_day = "2026-10-23"
        nd = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date=new_day, plan_id=None, baseline=0, op_no="B-ND-1",
            body="B新日期"))
        assert nd.status_code == 200, nd.text
        nd_plan = nd.json()["plan_id"]
        head_now = seat.get("/api/web/session").json()["head"]
        cross = seat.post("/api/web/daily-plans/versions", json={
            "plan_id": plan, "identity": auth["identity"],
            "key_version": auth["key_version"], "op_no": "B-ND-1",
            "baseline": head_now, "body": "串号旧路径",
            "content_fp": hashlib.sha256(
                "串号旧路径".encode("utf-8")).hexdigest()})
        assert cross.status_code == 409
        assert cross.json()["error"]["code"] == "OP_CONFLICT"
        assert seat.get("/api/web/pending-operations/B-ND-1").json() == {
            "status": "unknown"}
        assert seat.get(
            "/api/web/daily-plans/%s/versions/1" % nd_plan).status_code == 403
    finally:
        seat.close()


def test_concurrent_create_and_baseline_conflict(people):
    engine, app = people["engine"], people["app"]
    password = people["passwords"]["PD-C"]
    seats = [_login(app, engine, "PD-C", password, "DEVW%d" % i)
             for i in range(1, 5)]
    try:
        date = "2026-11-02"
        results = []
        barrier = threading.Barrier(2)

        def race_create(index, op_no, body):
            seat, auth = seats[index]
            barrier.wait(timeout=15)
            answer = seat.post("/api/web/personal/daily/versions",
                               json=_payload(auth, date=date, plan_id=None,
                                             baseline=0, op_no=op_no,
                                             body=body))
            results.append((index, answer.status_code, answer.json()))

        threads = [threading.Thread(target=race_create,
                                    args=(0, "C-CR-W1", "W1同日")),
                   threading.Thread(target=race_create,
                                    args=(1, "C-CR-W2", "W2同日"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert not [thread for thread in threads if thread.is_alive()]
        codes = sorted(item[1] for item in results)
        assert codes == [200, 409]
        winner = next(item for item in results if item[1] == 200)
        loser = next(item for item in results if item[1] == 409)
        assert loser[2]["error"]["code"] == "VERSION_CONFLICT"
        assert winner[2]["version"] == 1
        with engine.begin() as conn:
            rows = conn.execute(text(
                "SELECT plan_id, head FROM kg_personal_plan "
                "WHERE teacher='PD-C' AND plan_date=:d"), {"d": date}).fetchall()
            versions = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_version WHERE plan_id=:p"),
                {"p": rows[0][0]}).scalar()
            receipts = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_op WHERE teacher='PD-C' "
                "AND op_no IN ('C-CR-W1','C-CR-W2')")).scalar()
        assert len(rows) == 1 and int(rows[0][1]) == 1
        assert versions == 1 and receipts == 1
        # the same op number with the same content concurrently: both get
        # one identical receipt and only one version is written
        date2 = "2026-11-03"
        same = []
        barrier2 = threading.Barrier(2)

        def race_same(index):
            seat, auth = seats[index]
            barrier2.wait(timeout=15)
            answer = seat.post("/api/web/personal/daily/versions",
                               json=_payload(auth, date=date2, plan_id=None,
                                             baseline=0, op_no="C-SAME-1",
                                             body="同号同内容"))
            same.append((answer.status_code, answer.json()))

        threads2 = [threading.Thread(target=race_same, args=(0,)),
                    threading.Thread(target=race_same, args=(1,))]
        for thread in threads2:
            thread.start()
        for thread in threads2:
            thread.join(timeout=30)
        assert not [thread for thread in threads2 if thread.is_alive()]
        assert [item[0] for item in same] == [200, 200]
        assert same[0][1] == same[1][1]
        with engine.begin() as conn:
            cnt = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_plan WHERE teacher='PD-C' "
                "AND plan_date=:d"), {"d": date2}).scalar()
        assert cnt == 1
        # two different op numbers from the same baseline: exactly one
        # advances the head and the other keeps its local difference
        date3 = "2026-11-04"
        seat0, auth0 = seats[0]
        first = seat0.post("/api/web/personal/daily/versions", json=_payload(
            auth0, date=date3, plan_id=None, baseline=0, op_no="C-BASE-CR",
            body="基准初稿"))
        assert first.status_code == 200, first.text
        plan3 = first.json()["plan_id"]
        conflict = []
        barrier3 = threading.Barrier(2)

        def race_update(index, op_no, body):
            seat, auth = seats[index]
            barrier3.wait(timeout=15)
            answer = seat.post("/api/web/personal/daily/versions",
                               json=_payload(auth, date=date3, plan_id=plan3,
                                             baseline=1, op_no=op_no,
                                             body=body))
            conflict.append((index, answer.status_code, answer.json()))

        threads3 = [threading.Thread(target=race_update,
                                     args=(2, "C-BASE-A", "并发甲稿")),
                    threading.Thread(target=race_update,
                                     args=(3, "C-BASE-B", "并发乙稿"))]
        for thread in threads3:
            thread.start()
        for thread in threads3:
            thread.join(timeout=30)
        assert not [thread for thread in threads3 if thread.is_alive()]
        assert sorted(item[1] for item in conflict) == [200, 409]
        winner = next(item for item in conflict if item[1] == 200)
        loser = next(item for item in conflict if item[1] == 409)
        assert loser[2]["error"]["code"] == "VERSION_CONFLICT"
        assert winner[2]["version"] == 2 and winner[2]["baseline"] == 1
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT head FROM kg_personal_plan WHERE plan_id=:p"),
                {"p": plan3}).scalar()
            cnt = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_version WHERE plan_id=:p"),
                {"p": plan3}).scalar()
            lose_op = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_op WHERE teacher='PD-C' "
                "AND op_no=:o"),
                {"o": "C-BASE-A" if winner[0] == 3 else "C-BASE-B"}).scalar()
        assert int(row) == 2 and cnt == 2 and lose_op == 0
    finally:
        for seat, _ in seats:
            seat.close()


def test_failure_before_commit_rolls_back(people, monkeypatch):
    engine, app = people["engine"], people["app"]
    seat, auth = _login(app, engine, "PD-A", people["passwords"]["PD-A"])
    try:
        date = "2026-11-06"
        made = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date=date, plan_id=None, baseline=0, op_no="A-RB-0",
            body="原始版本"))
        assert made.status_code == 200, made.text
        r1 = made.json()
        with engine.begin() as conn:
            before = (
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_version")).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_op")).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_change")).scalar(),
            )
        from app.kindergarten import plan_records
        real = plan_records._record_change

        def boom(conn, **kwargs):
            raise RuntimeError("injected-change-failure")

        monkeypatch.setattr(plan_records, "_record_change", boom)
        try:
            with pytest.raises(RuntimeError):
                seat.post("/api/web/personal/daily/versions", json=_payload(
                    auth, date=date, plan_id=r1["plan_id"], baseline=1,
                    op_no="A-RB-1", body="失败版本"))
        finally:
            monkeypatch.setattr(plan_records, "_record_change", real)
        with engine.begin() as conn:
            after = (
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_version")).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_op")).scalar(),
                conn.execute(text(
                    "SELECT COUNT(*) FROM kg_personal_change")).scalar(),
                conn.execute(text(
                    "SELECT head FROM kg_personal_plan WHERE plan_id=:p"),
                    {"p": r1["plan_id"]}).scalar(),
            )
        assert after[:3] == before and int(after[3]) == 1
        assert seat.get(
            "/api/web/personal/daily/%s/versions/2" % r1["plan_id"]
        ).status_code == 404
        assert seat.get("/api/web/personal/operations/A-RB-1").json() == {
            "schema": 1, "status": "unknown"}
        retry = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date=date, plan_id=r1["plan_id"], baseline=1,
            op_no="A-RB-1", body="失败版本"))
        assert retry.status_code == 200
        assert retry.json()["version"] == 2
    finally:
        seat.close()


def test_synthetic_delete_marker_and_no_resurrection(people):
    engine, app = people["engine"], people["app"]
    seat, auth = _login(app, engine, "PD-B", people["passwords"]["PD-B"])
    try:
        date = "2026-11-07"
        made = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date=date, plan_id=None, baseline=0, op_no="B-DEL-CR",
            body="待删除"))
        assert made.status_code == 200, made.text
        plan_id = made.json()["plan_id"]
        with engine.begin() as conn:
            deleted = mark_deleted(conn, teacher="PD-B", plan_id=plan_id,
                                   baseline=1, op_no="B-DEL-1")
        assert deleted["kind"] == "delete" and deleted["version"] == 2
        assert deleted["result_version"] == 2 and deleted["baseline"] == 1
        assert deleted["content_fp"] == EMPTY_FP
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT head, deleted FROM kg_personal_plan WHERE plan_id=:p"),
                {"p": plan_id}).fetchone()
            tomb = conn.execute(text(
                "SELECT body, content_fp, size, deleted FROM "
                "kg_personal_version WHERE plan_id=:p AND version=2"),
                {"p": plan_id}).fetchone()
        assert tuple(row) == (2, 1)
        assert tuple(tomb) == ("", EMPTY_FP, 0, 1)
        hist = seat.get(
            "/api/web/personal/daily/%s/versions/2" % plan_id)
        assert hist.status_code == 200
        hb = hist.json()
        assert hb["kind"] == "delete" and hb["content_fp"] == EMPTY_FP
        assert "body" not in hb
        old = seat.get(
            "/api/web/personal/daily/%s/versions/1" % plan_id)
        assert old.status_code == 200 and old.json()["body"] == "待删除"
        back = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date=date, plan_id=plan_id, baseline=1, op_no="B-DEL-REV",
            body="复活尝试"))
        assert back.status_code == 409
        assert back.json()["error"]["code"] == "VERSION_CONFLICT"
        again = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date=date, plan_id=None, baseline=0, op_no="B-DEL-NEW",
            body="同日再建"))
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "VERSION_CONFLICT"
        # no HTTP delete route and the old path cannot resurrect it
        assert seat.delete(
            "/api/web/personal/daily/%s" % plan_id).status_code in (404, 405)
        old_try = seat.post("/api/web/daily-plans/versions", json={
            "plan_id": plan_id, "identity": auth["identity"],
            "key_version": auth["key_version"], "op_no": "B-DEL-OLD",
            "baseline": 2, "body": "旧路径",
            "content_fp": hashlib.sha256(
                "旧路径".encode("utf-8")).hexdigest()})
        assert old_try.status_code == 403
        # the old work_day plan can never be marked deleted
        with engine.begin() as conn:
            with pytest.raises(Exception) as caught:
                mark_deleted(conn, teacher="PD-B", plan_id=auth["plan_id"],
                             baseline=3, op_no="B-DEL-WD")
        assert getattr(caught.value, "detail", None) == "WORK_DAY_PROTECTED"
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT head, deleted FROM kg_personal_plan WHERE plan_id=:p"),
                {"p": auth["plan_id"]}).fetchone()
            none = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_op "
                "WHERE teacher='PD-B' AND op_no='B-DEL-WD'")).scalar()
        assert int(row[0]) >= 1 and int(row[1]) == 0 and none == 0
    finally:
        seat.close()


def test_scope_and_preset_facts_gate_personal(people):
    engine, app = people["engine"], people["app"]
    seat, auth = _login(app, engine, "PD-S", people["passwords"]["PD-S"])
    try:
        assert auth["personal_schema"] == 1
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_personal_plan SET class_id='PDX-S' "
                "WHERE teacher='PD-S' AND is_work_day=1"))
        changes = seat.get("/api/web/personal/changes")
        assert changes.status_code == 403
        assert changes.json()["error"]["code"] == "PERSONAL_SCOPE_MISMATCH"
        op = seat.get("/api/web/personal/operations/seed1")
        assert op.status_code == 403
        assert op.json()["error"]["code"] == "PERSONAL_SCOPE_MISMATCH"
        ver = seat.get(
            "/api/web/personal/daily/%s/versions/1" % auth["plan_id"])
        assert ver.status_code == 403
        assert ver.json()["error"]["code"] == "PERSONAL_SCOPE_MISMATCH"
        post = seat.post("/api/web/personal/daily/versions", json=_payload(
            auth, date="2026-12-05", plan_id=None, baseline=0,
            op_no="S-DRIFT-1", body="换班拒绝"))
        assert post.status_code == 403
        assert post.json()["error"]["code"] == "PERSONAL_SCOPE_MISMATCH"
        compat = seat.post("/api/web/daily-plans/versions", json={
            "plan_id": auth["plan_id"], "identity": auth["identity"],
            "key_version": auth["key_version"], "op_no": "S-COMPAT-1",
            "baseline": 3, "body": "换班兼容写",
            "content_fp": hashlib.sha256(
                "换班兼容写".encode("utf-8")).hexdigest()})
        assert compat.status_code == 403
        assert compat.json()["error"]["code"] == "PERSONAL_SCOPE_MISMATCH"
        with engine.begin() as conn:
            head = conn.execute(text(
                "SELECT head FROM kg_person WHERE teacher='PD-S'")).scalar()
            plans = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_plan "
                "WHERE teacher='PD-S'")).scalar()
            ops = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_op WHERE teacher='PD-S' "
                "AND op_no IN ('S-DRIFT-1','S-COMPAT-1')")).scalar()
        assert int(head) == 3 and plans == 1 and ops == 0
        assert seat.get(
            "/api/web/pending-operations/seed1").status_code == 200
    finally:
        seat.close()
    again, auth_again = _login(app, engine, "PD-S",
                               people["passwords"]["PD-S"])
    try:
        assert "personal_schema" not in auth_again
        assert "personal_schema" not in again.get("/api/web/session").json()
    finally:
        again.close()


def test_editor_generation_head_and_corrupt_history(people):
    engine, app = people["engine"], people["app"]
    seat, auth = _login(app, engine, "PD-E", people["passwords"]["PD-E"])
    try:
        assert auth["personal_schema"] == 1
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_person SET editor_generation=4 "
                "WHERE teacher='PD-E'"))
        stale = seat.get("/api/web/personal/changes")
        assert stale.status_code == 403
    finally:
        seat.close()
    fresh, auth_e = _login(app, engine, "PD-E", people["passwords"]["PD-E"])
    try:
        assert auth_e["identity"]["editor_generation"] == 4
        assert "personal_schema" not in auth_e
        changes = fresh.get("/api/web/personal/changes")
        assert changes.status_code == 403
        assert changes.json()["error"]["code"] == "PERSONAL_SCOPE_MISMATCH"
        old_read = fresh.get(
            "/api/web/daily-plans/%s/versions/1" % auth_e["plan_id"])
        assert old_read.status_code == 200
    finally:
        fresh.close()
    seat_h, auth_h = _login(app, engine, "PD-H", people["passwords"]["PD-H"])
    try:
        assert auth_h["personal_schema"] == 1
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_personal_plan SET head=head+1 "
                "WHERE teacher='PD-H' AND is_work_day=1"))
        refused = seat_h.get("/api/web/personal/changes")
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "PERSONAL_SCOPE_MISMATCH"
    finally:
        seat_h.close()
    seat_cr, auth_cr = _login(app, engine, "PD-CR",
                              people["passwords"]["PD-CR"])
    try:
        made = seat_cr.post("/api/web/personal/daily/versions",
                            json=_payload(auth_cr, date="2026-12-06",
                                          plan_id=None, baseline=0,
                                          op_no="CR-1", body="真实正文"))
        assert made.status_code == 200, made.text
        plan = made.json()["plan_id"]
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE kg_personal_version SET body='被破坏' "
                "WHERE plan_id=:p AND version=1"), {"p": plan})
        broken = seat_cr.get(
            "/api/web/personal/daily/%s/versions/1" % plan)
        assert broken.status_code == 409
        assert broken.json()["error"]["code"] == "PERSONAL_DATA_INVALID"
        feed = seat_cr.get("/api/web/personal/changes")
        assert feed.status_code == 409
        assert feed.json()["error"]["code"] == "PERSONAL_DATA_INVALID"
    finally:
        seat_cr.close()


def test_identity_bool_not_equal_and_js_limit(people):
    engine, app = people["engine"], people["app"]
    seat, auth = _login(app, engine, "PD-BOOL",
                        people["passwords"]["PD-BOOL"])
    try:
        assert auth["personal_schema"] == 1
        assert type(auth["identity"]["editor_generation"]) is int
        assert auth["identity"]["editor_generation"] == 1
        good = _payload(auth, date="2026-12-07", plan_id=None, baseline=0,
                        op_no="BOOL-1", body="布尔拒绝")
        bool_identity = dict(good, identity=dict(
            auth["identity"], editor_generation=True))
        answer = seat.post("/api/web/personal/daily/versions",
                           json=bool_identity)
        assert answer.status_code == 403
        assert answer.json()["error"]["code"] == "PERMISSION_DENIED"
        with engine.begin() as conn:
            made = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_op "
                "WHERE teacher='PD-BOOL'")).scalar()
        assert made == 3
        created = seat.post("/api/web/personal/daily/versions", json=good)
        assert created.status_code == 200, created.text
        plan = created.json()["plan_id"]
        huge = _payload(auth, date="2026-12-07", plan_id=plan,
                        baseline=2 ** 53 - 1, op_no="BOOL-2", body="越界")
        overflow = seat.post("/api/web/personal/daily/versions", json=huge)
        assert overflow.status_code == 422
        assert overflow.json()["error"]["code"] == "INVALID_INPUT"
    finally:
        seat.close()
