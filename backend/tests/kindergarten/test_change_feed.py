"""P3d-01 personal change stream on a fresh dedicated MySQL 8.4 database
(KGM_P26D_TEST_URL) with 0001..0004 installed.

Covers ordered paging, scope isolation, cursor tampering and expiry (410
CURSOR_EXPIRED), epoch rotation with full recovery, delete tombstones and
read-only reads.
"""
import hashlib
import os
from pathlib import Path
import re
import secrets

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.kindergarten.app import create_app
from app.kindergarten.db import check_engine
from app.kindergarten.plan_records import (EMPTY_FP, _encode_cursor,
                                           mark_deleted, provision_personal,
                                           rotate_epoch)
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


def _pairing(engine, prefix="DEVCF"):
    with engine.begin() as conn:
        return provision_device(conn, prefix + "-" + secrets.token_hex(4))


def _login(app, engine, teacher, password, prefix="DEVCF"):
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
def feed(garden_d):
    engine, app = garden_d
    creds = {}
    with engine.begin() as conn:
        for teacher, profile in (("CF-A", "PCFA"), ("CF-B", "PCFB")):
            password = secrets.token_urlsafe(24)
            provision_person(conn, teacher, password, site="CF1",
                             kindergarten="变更园", class_id="CF101",
                             profile_id=profile)
            provision_personal(conn, teacher=teacher)
            creds[teacher] = password
        password = secrets.token_urlsafe(24)
        provision_person(conn, "CF-U", password, site="CF1",
                         kindergarten="变更园", class_id="CF101",
                         profile_id="PCFU")
        creds["CF-U"] = password
    return {"engine": engine, "app": app, "passwords": creds}


def test_feed_pagination_scope_cursor_and_unready(feed):
    engine, app = feed["engine"], feed["app"]
    seat_a, auth_a = _login(app, engine, "CF-A", feed["passwords"]["CF-A"])
    seat_b, auth_b = _login(app, engine, "CF-B", feed["passwords"]["CF-B"])
    try:
        d1, d2 = "2026-11-10", "2026-11-11"
        r1 = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=d1, plan_id=None, baseline=0, op_no="F-CR-1",
            body="变更一")).json()
        assert seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=d1, plan_id=r1["plan_id"], baseline=1,
            op_no="F-UP-2", body="变更二")).status_code == 200
        assert seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=d1, plan_id=r1["plan_id"], baseline=2,
            op_no="F-UP-3", body="变更三")).status_code == 200
        assert seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=d2, plan_id=None, baseline=0, op_no="F-CR-4",
            body="第二日")).status_code == 200
        with engine.begin() as conn:
            changes_before = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_change")).scalar()
        first = seat_a.get("/api/web/personal/changes")
        assert first.status_code == 200
        body = first.json()
        assert set(body) == {"schema", "epoch", "items", "next_cursor",
                             "has_more"}
        assert body["schema"] == 1
        epoch = body["epoch"]
        assert type(epoch) is str and epoch
        with engine.begin() as conn:
            key_hex = conn.execute(text(
                "SELECT hmac_key FROM kg_personal_epoch "
                "WHERE teacher='CF-A'")).scalar()
        assert type(key_hex) is str and len(key_hex) == 64
        assert key_hex not in first.text
        assert type(body["next_cursor"]) is str and body["next_cursor"]
        assert re.fullmatch(r"[A-Za-z0-9_-]+", body["next_cursor"])
        items = body["items"]
        positions = [item["position"] for item in items]
        assert positions == sorted(positions)
        assert len(set(positions)) == len(positions)
        assert body["has_more"] is False
        last_ops = [item["op_no"] for item in items[-4:]]
        assert last_ops == ["F-CR-1", "F-UP-2", "F-UP-3", "F-CR-4"]
        for item in items:
            assert set(item) == RECEIPT_KEYS | {"body"}
            assert item["kind"] == "upsert" and item["status"] == "matched"
        assert items[-1]["body"] == "第二日"
        # paging with limit 2 walks every event once, ordered, no repeats
        seen = []
        cursor = None
        pages = 0
        while True:
            params = {"limit": 2}
            if cursor is not None:
                params["cursor"] = cursor
            page = seat_a.get("/api/web/personal/changes", params=params)
            assert page.status_code == 200
            pj = page.json()
            assert pj["epoch"] == epoch
            seen.extend(pj["items"])
            pages += 1
            if not pj["has_more"]:
                break
            cursor = pj["next_cursor"]
            assert pages < 20
        assert [item["position"] for item in seen] == positions
        assert pages == (len(positions) + 1) // 2
        p1 = seat_a.get("/api/web/personal/changes",
                        params={"limit": 2}).json()
        c1 = p1["next_cursor"]
        p1b = seat_a.get("/api/web/personal/changes",
                         params={"limit": 2, "cursor": c1}).json()
        p1c = seat_a.get("/api/web/personal/changes",
                         params={"limit": 2, "cursor": c1}).json()
        assert p1b == p1c and p1b["items"]
        assert seat_a.get("/api/web/personal/changes",
                          params={"limit": 0}).status_code == 422
        assert seat_a.get("/api/web/personal/changes",
                          params={"limit": 51}).status_code == 422
        assert seat_a.get("/api/web/personal/changes",
                          params={"limit": 50}).status_code == 200
        assert seat_a.get("/api/web/personal/changes",
                          params={"limit": 1}).status_code == 200
        # scope isolation: B sees only his own events; A's cursor refuses
        b_body = seat_b.get("/api/web/personal/changes",
                            params={"limit": 50}).json()
        assert all(item["plan_id"] != r1["plan_id"] for item in b_body["items"])
        b_positions = {item["position"] for item in b_body["items"]}
        assert b_positions.isdisjoint(positions)
        assert seat_b.get("/api/web/personal/changes",
                          params={"cursor": c1}).status_code == 410
        assert seat_b.get(
            "/api/web/personal/operations/F-CR-1").json() == {
                "schema": 1, "status": "unknown"}
        # tampered, unknown and ahead cursors all refuse with 410
        flipped = c1[:-1] + ("A" if c1[-1] != "A" else "B")
        assert seat_a.get("/api/web/personal/changes",
                          params={"cursor": flipped}).status_code == 410
        assert seat_a.get("/api/web/personal/changes",
                          params={"cursor": "not-a-cursor!!"}).status_code == 410
        future = _encode_cursor(auth_a["identity"], epoch, 999999, key_hex)
        assert seat_a.get("/api/web/personal/changes",
                          params={"cursor": future}).status_code == 410
        b_next = _encode_cursor(auth_a["identity"], epoch,
                                min(b_positions), key_hex)
        assert seat_a.get("/api/web/personal/changes",
                          params={"cursor": b_next}).status_code == 410
        wrong_key = _encode_cursor(auth_a["identity"], epoch,
                                   min(positions), "0" * 64)
        assert seat_a.get("/api/web/personal/changes",
                          params={"cursor": wrong_key}).status_code == 410
        assert seat_a.get("/api/web/personal/changes",
                          params={"cursor": c1 + "="}).status_code == 410
        expired = seat_a.get("/api/web/personal/changes",
                             params={"cursor": flipped})
        assert expired.json()["error"]["code"] == "CURSOR_EXPIRED"
        # successful reads never write content
        with engine.begin() as conn:
            changes_after = conn.execute(text(
                "SELECT COUNT(*) FROM kg_personal_change")).scalar()
        assert changes_after == changes_before
    finally:
        seat_a.close()
        seat_b.close()
    # an unprovisioned preset teacher is refused by every personal route
    seat_u, auth_u = _login(app, engine, "CF-U", feed["passwords"]["CF-U"])
    assert "personal_schema" not in auth_u
    assert "personal_schema" not in seat_u.get("/api/web/session").json()
    try:
        changes = seat_u.get("/api/web/personal/changes")
        assert changes.status_code == 409
        assert changes.json()["error"]["code"] == "PERSONAL_NOT_READY"
        said = seat_u.post("/api/web/personal/daily/versions", json=_payload(
            auth_u, date="2026-11-09", plan_id=None, baseline=0,
            op_no="U-1", body="未预置"))
        assert said.status_code == 409
        assert said.json()["error"]["code"] == "PERSONAL_NOT_READY"
        assert seat_u.get(
            "/api/web/personal/operations/U-1").status_code == 409
        assert seat_u.get(
            "/api/web/personal/daily/" + "1" * 32 + "/versions/1"
        ).status_code == 409
        compat = seat_u.post("/api/web/daily-plans/versions", json={
            "plan_id": auth_u["plan_id"], "identity": auth_u["identity"],
            "key_version": auth_u["key_version"], "op_no": "U-OLD-1",
            "baseline": 3, "body": "未预置兼容写",
            "content_fp": hashlib.sha256(
                "未预置兼容写".encode("utf-8")).hexdigest()})
        assert compat.status_code == 409
        assert compat.json()["error"]["code"] == "PERSONAL_NOT_READY"
        old_read = seat_u.get(
            "/api/web/daily-plans/%s/versions/1" % auth_u["plan_id"])
        assert old_read.status_code == 200
        assert seat_u.get(
            "/api/web/pending-operations/seed1").status_code == 200
    finally:
        seat_u.close()


def test_tombstone_epoch_rotation_and_recovery(feed):
    engine, app = feed["engine"], feed["app"]
    seat_a, auth_a = _login(app, engine, "CF-A", feed["passwords"]["CF-A"])
    seat_b, auth_b = _login(app, engine, "CF-B", feed["passwords"]["CF-B"])
    try:
        date = "2026-11-12"
        created = seat_a.post("/api/web/personal/daily/versions", json=_payload(
            auth_a, date=date, plan_id=None, baseline=0, op_no="F-DEL-CR",
            body="将被删除")).json()
        plan_id = created["plan_id"]
        with engine.begin() as conn:
            deleted = mark_deleted(conn, teacher="CF-A", plan_id=plan_id,
                                   baseline=1, op_no="F-DEL-1")
        assert deleted["kind"] == "delete"
        full = seat_a.get("/api/web/personal/changes",
                          params={"limit": 50}).json()
        epoch = full["epoch"]
        items = full["items"]
        by_op = {item["op_no"]: item for item in items}
        delete_item = by_op["F-DEL-1"]
        create_item = by_op["F-DEL-CR"]
        assert set(delete_item) == RECEIPT_KEYS
        assert delete_item["kind"] == "delete"
        assert delete_item["content_fp"] == EMPTY_FP
        assert "body" not in delete_item
        assert delete_item["version"] == 2
        assert delete_item["version"] > create_item["version"]
        assert delete_item["position"] > create_item["position"]
        assert delete_item["result_version"] == 2
        assert create_item["kind"] == "upsert"
        assert create_item["body"] == "将被删除"
        # B never sees A's delete marker
        b_full = seat_b.get("/api/web/personal/changes",
                            params={"limit": 50}).json()
        assert all(item["plan_id"] != plan_id for item in b_full["items"])
        assert "F-DEL-1" not in [item["op_no"] for item in b_full["items"]]
        # controlled recovery epoch switch expires old cursors only
        page = seat_a.get("/api/web/personal/changes",
                          params={"limit": 2}).json()
        old_cursor = page["next_cursor"]
        last_seen = page["items"][-1]["position"]
        restarted = create_app(engine=engine,
                               master_key=secrets.token_bytes(32),
                               origin=ORIGIN, isolated=True,
                               personal_enabled=True)
        with client(restarted) as other:
            other_auth = sign_in(other, "CF-A", feed["passwords"]["CF-A"],
                                 _pairing(engine, "DEVRESTART"))
            assert other_auth["personal_schema"] == 1
            resumed = other.get("/api/web/personal/changes",
                                params={"cursor": old_cursor, "limit": 2})
            assert resumed.status_code == 200
            assert resumed.json()["epoch"] == epoch
            assert resumed.json()["items"][0]["position"] > last_seen
        with engine.begin() as conn:
            rotated = rotate_epoch(conn, teacher="CF-A")
        assert type(rotated["epoch"]) is str and rotated["epoch"]
        assert rotated["epoch"] != epoch
        expired = seat_a.get("/api/web/personal/changes",
                             params={"cursor": old_cursor})
        assert expired.status_code == 410
        assert expired.json()["error"]["code"] == "CURSOR_EXPIRED"
        fresh = seat_a.get("/api/web/personal/changes",
                           params={"limit": 50})
        assert fresh.status_code == 200
        fb = fresh.json()
        assert fb["epoch"] == rotated["epoch"] and fb["epoch"] != epoch
        assert [i["position"] for i in fb["items"]] == \
            [i["position"] for i in items]
        first_new = seat_a.get("/api/web/personal/changes",
                               params={"limit": 3}).json()
        assert first_new["has_more"] is True
        nxt = seat_a.get("/api/web/personal/changes",
                         params={"cursor": first_new["next_cursor"],
                                 "limit": 3})
        assert nxt.status_code == 200 and nxt.json()["has_more"] is True
        assert seat_a.get("/api/web/personal/changes",
                          params={"cursor": old_cursor}).status_code == 410
    finally:
        seat_a.close()
        seat_b.close()
