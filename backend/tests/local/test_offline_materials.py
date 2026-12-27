"""Synthetic garden; real migrated SQLite, journal, expiry and sealed restart."""
import base64
import hashlib
import json
import struct
import time
import zlib

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from tests.local.test_protected_sync import Garden, call, choose, devices, login, save


def png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind+data))
    return (bytes.fromhex("89504e470d0a1a0a") + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((bytes(1)+bytes.fromhex("339966")*32)*32)) + chunk(b"IEND", b""))


def digest(value):
    return hashlib.sha256(value).hexdigest()


class School(Garden):
    missing = corrupt = deny = late = False
    interval = 10000

    def __init__(self, name="W1", documents=None):
        super().__init__(name, {} if documents is None else documents)
        self.now = int(time.time()*1000)
        self.records = {}
        self.images = {}

    def manifest(self, spring):
        term = "spring" if spring else "fall"
        plan = self.plan+"_old" if spring else self.plan
        bodies = ["观察树叶", "比较两种树叶"] if spring else self.documents[plan]
        versions = []
        for n, body in enumerate(bodies, 1):
            row = dict(record_id=plan, version=n, content_fp=digest(body.encode()), size=len(body.encode()))
            versions.append(row)
            self.records[f"offline/records/{plan}/versions/{n}"] = dict(row, body=body)
        photo = dict(attachment_id=plan+"_image", record_id=plan, version=1, mime="image/png",
                     available=not self.missing, size=len(png()), sha256=digest(png()))
        self.images["offline/attachments/"+photo["attachment_id"]] = dict(
            photo, data_b64=base64.b64encode(png()).decode())
        doc = dict(term_id=term, current_term_id="fall", terms=[dict(term_id="fall", name="秋季"),
                   dict(term_id="spring", name="春季")], config=dict(class_id=self.auth["identity"]["class_id"],
                   term_name="春季" if spring else "秋季", calendar="合成教学日历"), records=versions, attachments=[photo])
        return dict(doc, manifest_id=digest(json.dumps(doc, sort_keys=True, ensure_ascii=False,
                                                        separators=(",", ":")).encode()))

    def request(self, path, data=None):
        if path.startswith("offline/"):
            self.calls.append(path)
            if self.offline:
                raise TimeoutError()
            if self.deny:
                raise HTTPException(403, "COPY_LOCKED")
            if path.startswith("offline/manifest"):
                return self.manifest(path.endswith("=spring"))
            if path in self.images:
                return self.images[path]
            row = self.records[path]
            return dict(row, body="损坏") if self.corrupt else row
        value = super().request(path, data)
        if path == "session":
            value.update(verified_at=self.now, verify_interval_ms=self.interval,
                         verify_due_at=min(self.now+self.interval, value["expires_at"]))
            if self.late:
                self.now += self.interval
        return value


def build(devices, school):
    copy = devices(school.name, gateway=school)
    copy.clock = lambda: school.now
    return copy


def step(copy, state, action="prepare", item=""):
    view = state["materials"]
    return call(copy, state, action, term_id=view["term_id"], manifest_id=view["manifest_id"],
                item=item, confirm=True)


def test_independent_defaults_history_original_and_restart(devices):
    garden = School()
    one = build(devices, garden)
    a = login(one)
    assert not a["materials"] and not any(k.startswith("offline/") for k in garden.calls)
    a = choose(one, a, "manual")
    b = build(devices, School("W2", garden.documents))
    assert login(b)["mode"] == "unset"
    other = choose(b, login(b), "auto")
    for state in (a, other):
        view = state["materials"]
        assert view["done"] == 3 and not view["complete"] and view["term_id"] == "fall"
        assert view["config"]["calendar"] == "合成教学日历"
        assert [x["status"] for x in view["items"]] == ["ready"]*3+["pending"]
    assert not any("attachments/" in k or "term_id=" in k for k in garden.calls)
    a = save(one, a, "手动保存")
    a = save(one, a, "输入中", "stage")
    a = call(one, a, "catalog", term_id="spring")
    assert a["materials"]["done"] == 0
    a = step(one, a)
    assert a["materials"]["done"] == 1
    garden.offline = True
    interrupted = step(one, a)
    assert interrupted["materials"]["done"] == 1 and interrupted["material_error"] == "offline"
    one.shutdown()
    one = build(devices, garden)
    a = login(one, action="resume")
    assert a["draft"] == "输入中" and a["pending"] == 1 and a["offline"]
    a = call(one, a, "catalog", term_id="spring", local_only=True)
    assert step(one, a, "open-item", "r:PA_old:1")["materials"]["opened"]["body"] == "观察树叶"
    garden.offline = False
    a = step(one, a)
    assert a["materials"]["done"] == 2
    a = step(one, a, "fetch", "a:PA_old_image")
    assert a["materials"]["complete"] and a["draft"] == "输入中"
    assert garden.calls.count("offline/records/PA_old/versions/1") == 1
    garden.offline = True
    one.shutdown()
    one = build(devices, garden)
    a = login(one, action="resume")
    a = call(one, a, "catalog", term_id="spring", local_only=True)
    image = step(one, a, "open-item", "a:PA_old_image")["materials"]["opened"]
    assert base64.b64decode(image["data_b64"]) == png()
    assert "daily-plans/versions" not in garden.calls
    assert not call(b, other, "catalog", term_id="spring", local_only=True)["materials"]["items"]
    garden.offline = False
    d = choose(one, login(one, "D"), "manual")
    assert d["pending"] == 0 and d["draft"] is None and d["materials"]["config"]["class_id"] == "201"
    with pytest.raises(HTTPException):
        step(one, a, "open-item", "a:PA_old_image")
    assert not call(one, d, "catalog", term_id="spring", local_only=True)["materials"]["items"]


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_rolling_deadline_cold_restart(devices, offset):
    garden = School()
    c = build(devices, garden)
    s = choose(c, login(c), "manual")
    garden.now += 2000
    fresh = call(c, s, "verify")
    assert fresh["verify_due_at"] == s["verify_due_at"]+2000 < fresh["expires_at"] == s["expires_at"]
    garden.offline = True
    s = save(c, fresh, "未传")
    s = save(c, s, "草稿", "stage")
    c.shutdown()
    c = build(devices, garden)
    garden.now = fresh["verify_due_at"] + offset
    if offset < 0:
        s = login(c, action="resume")
        assert s["verify_due_at"] == fresh["verify_due_at"] and s["verified_at"] == fresh["verified_at"]
        assert s["draft"] == "草稿" and s["pending"] == 1
        garden.now += 1
        with pytest.raises(HTTPException) as denied:
            step(c, s, "open-item", "r:PA:1")
        assert denied.value.status_code == 403
        assert save(c, s, "最后输入", "rescue")["protected"]
        with pytest.raises(HTTPException):
            save(c, s, "旧票", "rescue")
    else:
        with pytest.raises(HTTPException) as denied:
            login(c, action="resume")
        assert denied.value.status_code == 403
    assert c.ticket is None
    garden.offline = False
    restored = login(c)
    assert restored["mode"] == "manual" and restored["pending"] == 1
    assert restored["draft"] == ("最后输入" if offset < 0 else "草稿")
    assert "daily-plans/versions" not in garden.calls


def test_receipt_first_then_receive_never_replay(devices):
    garden = School()
    c = build(devices, garden)
    s = choose(c, login(c), "manual")
    garden.lost = True
    s = call(c, save(c, s, "已提交"), "upload")
    assert s["next_status"] == "unknown"
    op = s["versions"][0]["op_no"]
    garden.offline = True
    s = save(c, s, "未决期输入", "stage")
    c.shutdown()
    c = build(devices, garden)
    s = login(c, action="resume")
    assert s["draft"] == "未决期输入" and s["next_status"] == "unknown"
    garden.calls.clear()
    garden.offline = False
    s = call(c, s, "sync")
    assert garden.calls[0] == "session"
    assert garden.calls.index("pending-operations/"+op) < garden.calls.index("offline/manifest")
    assert s["draft"] == "未决期输入" and s["pending"] == 0 and s["materials"]["done"] == 4
    assert "daily-plans/versions" not in garden.calls


@pytest.mark.parametrize("fault", ["late", "deny", "disabled", "class", "generation", "partial"])
def test_expiry_revocation_and_binding_preempt_transfer(devices, fault, monkeypatch):
    garden = School()
    c = build(devices, garden)
    s = save(c, choose(c, login(c), "auto"), "保留")
    garden.calls.clear()
    original = garden.request

    def changed(path, data=None):
        result = original(path, data)
        if path == "session":
            if fault == "class":
                result["identity"] = dict(result["identity"], class_id="102")
            if fault == "generation":
                result["identity"] = dict(result["identity"], session_generation=88)
            if fault == "partial":
                del result["verify_interval_ms"]
        return result

    monkeypatch.setattr(garden, "request", changed)
    setattr(garden, fault, True)
    with pytest.raises(HTTPException) as refused:
        call(c, s, "sync")
    assert refused.value.status_code == 403 and c.ticket is None
    assert garden.calls == (["session", "offline/manifest"] if fault == "deny" else ["session"])
    with c.engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM copy_lease")) == 0
        assert db.scalar(text("SELECT status FROM protected_delivery")) == "pending"


def test_disk_full_corrupt_and_missing_do_not_advance(devices):
    garden = School()
    c = build(devices, garden)
    garden.corrupt = True
    s = choose(c, login(c), "manual")
    assert s["ready"] and s["material_error"] == "invalid" and s["materials"]["done"] == 0
    garden.corrupt = False
    garden.missing = True
    s = call(c, s, "sync")
    assert s["materials"]["done"] == 3 and not s["materials"]["complete"]
    assert s["materials"]["items"][-1]["status"] == "missing"
    garden.missing = False
    s = step(c, s)
    assert s["material_error"] == "changed"
    s = save(c, s, "保留原输入", "stage")
    with c.engine.begin() as db:
        db.exec_driver_sql("""CREATE TRIGGER full_disk BEFORE INSERT ON copy_material
                            BEGIN SELECT RAISE(ABORT,'full'); END""")
    s = step(c, s)
    assert s["material_error"] == "disk" and s["draft"] == "保留原输入"
    assert s["materials"]["done"] == 3 and not s["materials"]["complete"]
    with c.engine.begin() as db:
        db.exec_driver_sql("DROP TRIGGER full_disk")
    s = step(c, s)
    assert s["materials"]["complete"] and not s["material_error"]
    assert garden.calls.count("offline/attachments/PA_image") == 2
    assert "daily-plans/versions" not in garden.calls


@pytest.mark.parametrize("fault", ["late", "revoked", "damaged"])
def test_attachment_response_cannot_cross_authorization(devices, fault):
    class Delayed(School):
        def request(self, path, data=None):
            response = super().request(path, data)
            if path.startswith("offline/attachments/"):
                if fault == "late":
                    self.now += self.interval
                elif fault == "revoked":
                    self.disabled = True
                else:
                    response = dict(response, data_b64=base64.b64encode(png()[:-1]+b"x").decode())
            return response

    garden = Delayed()
    c = build(devices, garden)
    s = choose(c, login(c), "manual")
    if fault == "damaged":
        result = step(c, s, "fetch", "a:PA_image")
        assert result["material_error"] == "invalid" and not result["materials"]["complete"]
    else:
        with pytest.raises(HTTPException) as denied:
            step(c, s, "fetch", "a:PA_image")
        assert denied.value.status_code == 403 and c.ticket is None
    with c.engine.connect() as db:
        assert db.scalar(text("SELECT COUNT(*) FROM copy_material")) == 3
    assert "daily-plans/versions" not in garden.calls


def test_manual_save_storage_error_and_rescue_retry(devices):
    school = School()
    c = build(devices, school)
    s = choose(c, login(c), "manual")
    s = save(c, s, "输入一", "stage")
    with c.engine.begin() as db:
        for table in ("copy_input", "protected_daily_version"):
            db.exec_driver_sql(f"""CREATE TRIGGER block_{table} BEFORE INSERT ON {table}
                               BEGIN SELECT RAISE(ABORT,'full'); END""")
    with pytest.raises(HTTPException) as failed:
        save(c, s, "输入二")
    assert failed.value.status_code == 507
    assert call(c, s, "read")["draft"] == "输入一"
    school.now = s["verify_due_at"]
    with pytest.raises(HTTPException) as failed:
        save(c, s, "输入二", "rescue")
    assert failed.value.status_code == 507 and c.ticket is None
    with c.engine.begin() as db:
        assert db.scalar(text("SELECT COUNT(*) FROM protected_delivery")) == 0
        assert db.scalar(text("SELECT body FROM copy_input")) == "输入一"
        db.exec_driver_sql("DROP TRIGGER block_copy_input")
        db.exec_driver_sql("DROP TRIGGER block_protected_daily_version")
    assert save(c, s, "输入二", "rescue")["protected"]
    assert login(c)["draft"] == "输入二"
    assert "daily-plans/versions" not in school.calls


def clear_decision(c, state, number="local-1", history=False, **changes):
    data = dict(ticket=state["ticket"], scope="copy", request_id=number)
    if not history:
        data.update(confirm=True, revision=state["revision"])
    data.update(changes)
    before = list(c.connection.calls)
    try:
        return c.dispatch("clear-receipt" if history else "clear-permission", data)
    finally:
        assert c.connection.calls == before


def refuse_clear(c, state, status=409, **kwargs):
    with pytest.raises(HTTPException) as refused:
        clear_decision(c, state, **kwargs)
    assert refused.value.status_code == status


def permissions(c):
    with c.engine.connect() as db:
        return db.exec_driver_sql("SELECT * FROM copy_clear_permission ORDER BY target,request_id").all()


def test_clear_permission_receipt_lost_reply_and_restart(devices):
    school = School()
    c = build(devices, school)
    s = login(c)
    refuse_clear(c, s)
    s = choose(c, s, "manual")
    for invalid in (dict(scope="online"), dict(scope="local"), dict(confirm=1), dict(confirm=False),
                    dict(number=""), dict(number="x"*65), dict(number="../1"), dict(revision=True),
                    dict(revision=0), dict(device="W2"), dict(teacher="B"), dict(completed=True)):
        refuse_clear(c, s, **invalid)
    assert permissions(c) == []
    school.offline = True
    s = call(c, s, "verify")
    assert s["offline"]
    expected = dict(scope="copy", request_id="local-1", decided_at=school.now, authorized=True,
                    completed=False, historical=False, original_authorized=True)
    assert clear_decision(c, s) == expected
    stored = permissions(c)
    assert len(stored) == 1 and call(c, s, "read") == s
    school.now += 1
    assert clear_decision(c, s) == expected
    c.shutdown()
    c = build(devices, school)
    reopened = login(c, action="resume")
    refuse_clear(c, s, 403, history=True)
    assert clear_decision(c, reopened, history=True) == dict(expected, authorized=False, historical=True)
    assert clear_decision(c, reopened) == expected
    assert permissions(c) == stored and reopened["materials"] == s["materials"]
    assert reopened["body"] == s["body"] and reopened["versions"] == s["versions"]
    school.offline = False
    other = login(c, "B")
    refuse_clear(c, other, 404, history=True)
    refuse_clear(c, reopened, 403)
    second = build(devices, School("W2", school.documents))
    refuse_clear(second, login(second), 404, history=True)
    fresh = login(c)
    assert clear_decision(c, fresh, history=True) == dict(expected, authorized=False, historical=True)
    refuse_clear(c, fresh)
    assert permissions(c) == stored
    school.disabled = True
    with pytest.raises(HTTPException):
        call(c, fresh, "verify")
    for history in (False, True):
        refuse_clear(c, fresh, 403, history=history)
    assert permissions(c) == stored


@pytest.mark.parametrize("status", ["draft", "pending", "unknown", "failed", "conflict", "confirmed"])
def test_clear_never_reuses_stale_permission(devices, status):
    garden = School()
    c = build(devices, garden)
    s = choose(c, login(c), "manual")
    original = clear_decision(c, s)
    before = permissions(c)
    s = save(c, s, "本机修改", "stage" if status == "draft" else "save")
    if status == "conflict":
        garden.documents["PA"].append("园所修改")
        s = call(c, s, "sync")
    if status in ("confirmed", "unknown"):
        garden.lost = status == "unknown"
        s = call(c, s, "upload")
    if status == "failed":
        with c.engine.begin() as db:
            db.exec_driver_sql("UPDATE protected_delivery SET status='failed' WHERE status='pending'")
        s = call(c, s, "read")
    if status != "draft":
        assert s["versions"][0]["status"] == status
    refuse_clear(c, s)
    assert clear_decision(c, s, history=True) == dict(original, authorized=False, historical=True)
    assert permissions(c) == before and call(c, s, "read") == s
    if status == "confirmed":
        assert clear_decision(c, s, number="local-2")["authorized"]
    else:
        refuse_clear(c, s, number="local-2")
        assert permissions(c) == before


def test_clear_denies_failed_staging_and_rolls_back_at_deadline(devices):
    garden = School()
    c = build(devices, garden)
    s = choose(c, login(c), "auto")
    with c.engine.begin() as db:
        db.exec_driver_sql("""CREATE TRIGGER full_input BEFORE INSERT ON copy_input
            BEGIN SELECT RAISE(ABORT,'full'); END""")
    with pytest.raises(HTTPException) as full:
        save(c, s, "未落盘", "stage")
    assert full.value.status_code == 507
    refuse_clear(c, s)
    s = save(c, s, s["body"], "stage")
    due = s["verify_due_at"]
    ticks = iter([due-1, due-1, due])
    c.clock = lambda: next(ticks, due)
    refuse_clear(c, s, 403)
    assert permissions(c) == []
    refuse_clear(c, s, 403, history=True)
    assert permissions(c) == []


def test_clear_local_routes_require_host_origin_and_explicit_confirmation(devices, tmp_path):
    from fastapi.testclient import TestClient
    from app.local.app import create_local_app

    garden = School()
    c = build(devices, garden)
    s = choose(c, login(c), "manual")
    origin = "http://127.0.0.1:39127"
    token = "isolated-local-clear-test-authorization"
    app = create_local_app(port=39127, session_token=token, data_dir=tmp_path/"manual",
                           protected_delivery=c)
    permit = "/api/protected-copy/clear-permission"
    lookup = "/api/protected-copy/clear-receipt"
    body = dict(ticket=s["ticket"], request_id="C-1", scope="copy")
    before = list(garden.calls)
    try:
        with TestClient(app, base_url=origin) as page:
            assert page.post(permit, headers={"Origin": origin}, json=body).status_code == 401
            page.headers["X-App-Session"] = token
            assert page.post(lookup, json=body).status_code == 403
            page.headers["Origin"] = origin
            assert page.post(lookup, json=body).status_code == 404
            answer = page.post(permit, json=dict(body, revision=s["revision"]))
            assert answer.status_code == 409 and answer.json()["error"]["code"] == "COPY_CHANGED"
            assert not permissions(c)
            approved = page.post(permit, json=dict(body, revision=s["revision"], confirm=True))
            assert approved.status_code == 200 and approved.json()["authorized"] is True
            assert approved.json()["completed"] is False
            past = page.post(lookup, json=body)
            assert past.status_code == 200
            assert past.json() == dict(approved.json(), historical=True, authorized=False)
            assert len(permissions(c)) == 1 and garden.calls == before
            assert page.get("/api/local/context").json()["status"] == "uninitialized"
            with app.state.runtime.session() as db:
                assert db.scalar(text("SELECT count(*) FROM copy_clear_permission")) == 0
    finally:
        app.state.runtime.dispose()
