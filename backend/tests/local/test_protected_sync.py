"""Synthetic transport faults; journal, preferences, lease and routes are real."""
import hashlib
import secrets
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from app.local.app import create_local_app
from app.local.migrate import ensure_local_schema
from app.local.pending_delivery import ProtectedDelivery
from app.local.protected_sync import DeviceSync


class Garden:
    origin = "http://127.0.0.1:39126"
    offline = disabled = lost = False
    profile = "PA"
    generation = 0

    def __init__(self, name, documents):
        self.name = name
        self.device = secrets.token_urlsafe()
        self.documents = documents
        self.calls = []
        self.token = self.guard = ""

    def request(self, path, data=None):
        self.calls.append(path)
        if self.offline:
            raise TimeoutError()
        if path == "login":
            self.generation += 1
            self.token, self.guard = secrets.token_urlsafe(), secrets.token_hex(32)
            account = data["teacher"]
            self.plan = self.profile if account == "alice" else account
            self.documents.setdefault(self.plan, ["初稿", "修订", "基准"])
            identity = dict(teacher="教师A" if account == "alice" else account,
                            site="S2" if account == "D" else "S1",
                            kindergarten="乙园" if account == "D" else "甲园",
                            profile_id=self.plan, class_id="201" if account == "D" else "101",
                            device=self.name, session_generation=self.generation,
                            editor_generation=3, date="2026-10-19")
            self.auth = dict(authenticated=True, boundary="kindergarten", account=account,
                             identity=identity, guard=self.guard, plan_id=self.plan,
                             slot=self.name+self.plan, key_version=1,
                             expires_at=int(time.time()*1000)+60000)
            return self.request("session")
        if self.disabled:
            raise HTTPException(403, "PERSON_DISABLED")
        if path == "logout":
            return {"revoked": True}
        doc = self.documents[self.plan]
        if path == "session":
            return dict(self.auth, head=len(doc))
        if path == "daily-plans/versions":
            assert data["identity"] == self.auth["identity"] and data["plan_id"] == self.plan
            assert data["baseline"] == len(doc)
            doc.append(data["body"])
            self.receipt = dict(data, status="matched", version=len(doc), result_version=len(doc))
            if self.lost:
                raise ConnectionResetError()
            return self.receipt
        if path.startswith("pending-operations/"):
            assert path == "pending-operations/" + self.receipt["op_no"]
            return self.receipt
        version = int(path.rsplit("/", 1)[1])
        assert path == f"daily-plans/{self.plan}/versions/{version}"
        if getattr(self, "receipt", {}).get("version") == version and self.receipt["plan_id"] == self.plan:
            return self.receipt
        body = doc[version-1]
        return dict(status="matched", plan_id=self.plan, version=version, result_version=version,
                    body=body, content_fp=hashlib.sha256(body.encode()).hexdigest())


@pytest.fixture
def devices(tmp_path):
    documents, vault, controllers = {}, {}, []

    def seal(data):
        key = secrets.token_bytes(32)
        vault[key] = data
        return key

    def build(name="W1", gateway=None):
        path = tmp_path / (name+".sqlite")
        ensure_local_schema(path)
        engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)
        copy = DeviceSync(engine=engine, connection=gateway or Garden(name, documents),
                          seal=seal, open_sealed=vault.__getitem__, isolated=True)
        controllers.append(copy)
        return copy

    yield build
    for copy in controllers:
        copy.shutdown()


def login(copy, account="alice", action="login", password="fixture"):
    return copy.dispatch(action, dict(teacher=account, password=password, page=copy.page))


def call(copy, state, action, **kwargs):
    return copy.dispatch(action, dict(ticket=state["ticket"], revision=state["revision"], **kwargs))


def choose(copy, state, mode):
    return call(copy, state, "choose", confirm=True, pending=state["pending"],
                next_status=state["next_status"], mode=mode)


def save(copy, state, body, action="save"):
    return call(copy, state, action, expected=len(state["versions"]), baseline=state["baseline"], body=body)


def test_device_preferences_receive_and_manual_only(devices):
    one, two = devices(), devices("W2")
    a, b = login(one), login(two)
    assert a["mode"] == b["mode"] == "unset" and not a["ready"]
    assert not any("daily-plans" in path for path in one.connection.calls)
    with pytest.raises(HTTPException):
        save(one, a, "未选")
    a = choose(one, a, "auto")
    b = choose(two, b, "manual")
    assert a["body"] == b["body"] == "基准"
    a = save(one, a, "树叶一")
    assert a["pending"] == 1
    a = call(one, a, "sync")
    assert a["next_status"] is None and a["versions"][0]["result_version"] == 4
    b = call(two, b, "sync")
    assert b["body"] == "树叶一" and b["baseline"] == 4
    b = save(two, b, "树叶二")
    assert call(two, b, "sync")["pending"] == 1
    assert "daily-plans/versions" not in two.connection.calls
    b = call(two, b, "upload")
    assert b["pending"] == 0 and b["baseline"] == 5
    a = call(one, a, "sync")
    assert a["body"] == "树叶二"
    a = save(one, a, "树叶三")
    assert a["versions"][-1]["baseline"] == 5
    call(one, a, "logout")
    assert call(two, b, "sync")["mode"] == "manual"
    assert login(one)["mode"] == "auto"


def test_preference_scope_and_switch_guard(devices):
    copy = devices()
    a = save(copy, choose(copy, login(copy), "manual"), "私有版本")
    with pytest.raises(HTTPException):
        call(copy, a, "choose", confirm=True, pending=0, mode="auto", next_status="pending")
    assert call(copy, a, "read")["mode"] == "manual"
    local = choose(copy, a, "local")
    assert local["versions"] == [] and local["pending"] == 1 and not local["ready"]
    for op in ("upload", "save"):
        with pytest.raises(HTTPException):
            call(copy, local, op)
    for name in ("B", "D"):
        other = login(copy, name)
        assert other["mode"] == "unset" and other["pending"] == 0
        with pytest.raises(HTTPException):
            call(copy, a, "sync")
        assert call(copy, other, "read")["ticket"] == other["ticket"]
    copy.connection.profile = "PA2"
    assert login(copy)["mode"] == "unset"
    copy.connection.profile = "PA"
    restored = login(copy)
    assert restored["mode"] == "local"
    restored = choose(copy, restored, "auto")
    assert restored["body"] == "私有版本" and restored["versions"] == a["versions"]
    assert "daily-plans/versions" not in copy.connection.calls
    assert call(copy, restored, "sync")["pending"] == 0


def test_offline_reopen_disable_before_any_upload(devices):
    copy = devices()
    gateway = copy.connection
    a = choose(copy, login(copy), "auto")
    gateway.offline = True
    a = call(copy, a, "sync")
    assert a["offline"]
    a = save(copy, a, "离线版本")
    a = save(copy, a, "到期前输入", "stage")
    with copy.engine.connect() as db:
        blob = db.scalar(text("SELECT sealed FROM copy_lease"))
        assert gateway.token.encode() not in blob and b"fixture" not in blob
    copy.shutdown()
    reopened = devices(gateway=gateway)
    with pytest.raises(HTTPException):
        login(reopened, action="resume", password="wrong")
    resumed = login(reopened, action="resume")
    assert resumed["offline"] and resumed["expires_at"] == a["expires_at"]
    assert resumed["draft"] == "到期前输入" and resumed["versions"] == a["versions"]
    gateway.offline, gateway.disabled = False, True
    gateway.calls.clear()
    with pytest.raises(HTTPException) as error:
        call(reopened, resumed, "sync")
    assert error.value.detail == "PERSON_DISABLED"
    assert gateway.calls == ["session"]
    with pytest.raises(HTTPException):
        call(reopened, resumed, "read")
    with reopened.engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM copy_lease")) == 0
        assert db.scalar(text("SELECT body FROM copy_input")) == "到期前输入"
        assert db.scalar(text("SELECT status FROM protected_delivery")) == "pending"
    gateway.disabled = False
    assert login(reopened, "B")["pending"] == 0


def test_unknown_lookup_conflict_and_expired_input(devices):
    copy = devices()
    a = choose(copy, login(copy), "auto")
    copy.connection.lost = True
    a = call(copy, save(copy, a, "丢答"), "sync")
    assert a["next_status"] == "unknown"
    op = a["versions"][0]["op_no"]
    a = call(copy, a, "sync")
    assert "pending-operations/"+op in copy.connection.calls
    assert a["pending"] == 0
    a = save(copy, a, "保留本机")
    copy.connection.documents["PA"].append("并发园所")
    a = call(copy, a, "sync")
    assert a["next_status"] == "conflict" and a["body"] == "保留本机"
    assert a["versions"][-1]["remote_body"] == "并发园所"
    assert copy.connection.calls.count("daily-plans/versions") == 1
    copy.auth["expires_at"] = 0
    with pytest.raises(HTTPException):
        call(copy, a, "read")
    assert save(copy, a, "到期输入", "rescue") == {"protected": True}
    with pytest.raises(HTTPException):
        save(copy, a, "迟写", "rescue")
    assert login(copy)["draft"] == "到期输入"


def test_guarded_routes_unconfigured_profile_untouched(devices, tmp_path):
    copy = devices()
    origin = "http://127.0.0.1:39127"
    token = secrets.token_urlsafe()
    app = create_local_app(port=39127, session_token=token, data_dir=tmp_path/"manual",
                           protected_delivery=copy)
    root = "/api/protected-copy/"
    try:
        with TestClient(app, base_url=origin) as page:
            assert page.get(root+"entry").status_code == 401
            page.headers["X-App-Session"] = token
            assert page.post(root+"login", json={}).status_code == 403
            page.headers["Origin"] = origin
            nonce = page.get(root+"entry").json()["page"]
            a = page.post(root+"login", json=dict(page=nonce, teacher="alice", password="fixture")).json()
            assert a["identity"]["teacher"] == "教师A" and a["mode"] == "unset"
            assert page.post(root+"choose", json=dict(ticket=a["ticket"], revision=0,
                             pending=0, mode="manual", confirm=False)).status_code == 409
            assert page.get("/api/local/context").json()["status"] == "uninitialized"
            with app.state.runtime.session() as db:
                for table in ("copy_choice", "copy_lease", "protected_delivery"):
                    assert db.scalar(text("SELECT count(*) FROM "+table)) == 0
    finally:
        app.state.runtime.dispose()


def test_legacy_journal_upgrade_needs_explicit_choice(devices):
    copy = devices()
    old = ProtectedDelivery(engine=copy.engine, connection=copy.connection, isolated=True)
    original = old.login(dict(page=old.page, teacher="alice", password="fixture"))
    saved = old.save(dict(ticket=original["ticket"], expected=0, body="旧版待传"))
    old.logout(original["ticket"])
    a = login(copy)
    assert a["pending"] == 1 and a["mode"] == "unset" and a["versions"] == []
    assert call(copy, a, "sync")["body"] == ""
    a = choose(copy, a, "manual")
    assert a["versions"] == saved["versions"] and a["body"] == "旧版待传"
    assert "daily-plans/versions" not in copy.connection.calls
    copy.connection.offline = True
    with pytest.raises(TimeoutError):
        call(copy, a, "logout")
    with pytest.raises(HTTPException):
        login(copy, action="resume")
    assert copy.ticket is None
    copy.connection.offline = False
    assert login(copy)["versions"] == saved["versions"]


def test_auto_to_manual_rejects_delayed_tick_and_never_pushes(devices):
    copy = devices()
    auto = choose(copy, login(copy), "auto")
    queued = save(copy, auto, "尚未发送")
    manual = choose(copy, queued, "manual")
    with pytest.raises(HTTPException) as stale:
        call(copy, queued, "sync")
    assert stale.value.status_code == 409
    assert call(copy, manual, "sync")["pending"] == 1
    assert "daily-plans/versions" not in copy.connection.calls
    assert call(copy, manual, "upload")["pending"] == 0
    assert copy.connection.calls.count("daily-plans/versions") == 1
