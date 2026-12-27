import time

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from app.local.app import create_local_app
from app.local.migrate import ensure_local_schema
from app.local.pending_delivery import ProtectedDelivery


class FaultConnection:
    """Inject faults after a durable intent. Authentication is tested in MySQL."""
    origin = "http://127.0.0.1:39126"
    fault = None
    sends = 0

    def request(self, path, data=None):
        if path == "login":
            teacher = data["teacher"]
            self.auth = dict(boundary="kindergarten", authenticated=True, slot=teacher,
                             plan_id="plan" + teacher, identity={"teacher": teacher}, head=3,
                             key_version=1, guard=teacher, expires_at=int(time.time()*1000)+60000)
            return self.auth
        if path == "session":
            return self.auth
        if path == "logout":
            return {"revoked": True}
        if path == "daily-plans/versions":
            self.sends += 1
            if self.fault == "conflict":
                raise HTTPException(409, "VERSION_CONFLICT")
            if self.fault == "failed":
                raise HTTPException(422, "INVALID_INPUT")
            self.receipt = dict(data, status="matched", version=data["baseline"]+1,
                                result_version=data["baseline"]+1)
            if self.fault == "lost":
                raise ConnectionResetError()
            return self.receipt
        if path.startswith("pending-operations/"):
            assert path.endswith(self.receipt["op_no"])
            return self.receipt
        if self.fault == "conflict":
            return dict(plan_id=self.auth["plan_id"], version=3, body="园所正文")
        if self.fault == "wrong":
            return dict(self.receipt, body="错配")
        return self.receipt


@pytest.fixture
def copy_db(tmp_path):
    path = tmp_path / "copy.sqlite"
    ensure_local_schema(path)
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)
    try:
        yield engine
    finally:
        engine.dispose()


def opened(engine, gateway, teacher="A"):
    copy = ProtectedDelivery(engine=engine, connection=gateway, isolated=True)
    auth = copy.login(dict(page=copy.page, teacher=teacher, password="fixture"))
    return copy, auth["ticket"]


@pytest.mark.parametrize(("fault", "status"), [
    ("conflict", "conflict"), ("lost", "unknown"), ("wrong", "unknown"), ("failed", "failed")
])
def test_reopen_preserves_versions_and_never_replays(copy_db, fault, status):
    gateway = FaultConnection()
    gateway.fault = fault
    copy, ticket = opened(copy_db, gateway)
    first = copy.save(dict(ticket=ticket, expected=0, body="本机一"))["versions"][0]
    assert first["status"] == "pending" and gateway.sends == 0
    assert copy.deliver(ticket, False)["versions"][0]["status"] == status
    copy.save(dict(ticket=ticket, expected=1, body="本机二"))
    copy.logout(ticket)
    with pytest.raises(HTTPException):
        copy.deliver(ticket, True)
    copy_db.dispose()
    copy, other = opened(copy_db, gateway, "B")
    assert copy._snapshot()["versions"] == []
    with pytest.raises(HTTPException):
        copy.save(dict(ticket=ticket, expected=0, body="旧页迟答"))
    copy.logout(other)
    copy, current = opened(copy_db, gateway)
    a, b = copy._snapshot()["versions"]
    assert (a["body"], b["body"]) == ("本机一", "本机二")
    assert b["previous_op"] == a["op_no"] == first["op_no"]
    assert a["status"] == status and b["status"] == "pending"
    if status != "failed":
        with pytest.raises(HTTPException):
            copy.deliver(current, False)
    if status == "unknown":
        gateway.fault = None
        assert copy.deliver(current, True)["versions"][0]["status"] == "confirmed"
    if status == "conflict":
        assert a["remote_body"] == "园所正文"
    assert gateway.sends == 1


def test_interrupted_switch_rejects_old_page_and_ticket(copy_db):
    class Interrupted(FaultConnection):
        def request(self, path, data=None):
            if path == "login" and data["teacher"] == "B":
                raise ConnectionResetError()
            return super().request(path, data)

    copy, ticket = opened(copy_db, Interrupted())
    copy.save(dict(ticket=ticket, expected=0, body="原账号未传版本"))
    page = copy.page
    with pytest.raises(ConnectionResetError):
        copy.login(dict(page=page, teacher="B", password="fixture"))
    with pytest.raises(HTTPException):
        copy.save(dict(ticket=ticket, expected=1, body="旧页迟写"))
    with pytest.raises(HTTPException):
        copy.login(dict(page=page, teacher="A", password="fixture"))
    restored = copy.login(dict(page=copy.page, teacher="A", password="fixture"))
    assert [v["body"] for v in restored["versions"]] == ["原账号未传版本"]


def test_rollback_and_expired_copy(copy_db):
    copy, ticket = opened(copy_db, FaultConnection())
    with copy_db.begin() as conn:
        conn.exec_driver_sql("""CREATE TRIGGER interrupt BEFORE INSERT ON protected_delivery
            BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    with pytest.raises(IntegrityError):
        copy.save(dict(ticket=ticket, expected=0, body="输入"))
    with copy_db.connect() as conn:
        for table in ("protected_daily_version", "protected_delivery"):
            assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
    copy.auth["expires_at"] = 0
    with pytest.raises(HTTPException):
        copy.save(dict(ticket=ticket, expected=0, body="迟到"))
    assert copy.ticket is None


def test_guarded_copy_http_and_local_separation(copy_db, tmp_path):
    copy = ProtectedDelivery(engine=copy_db, connection=FaultConnection(), isolated=True)
    origin = "http://127.0.0.1:39127"
    app = create_local_app(port=39127, session_token="test-launch", data_dir=tmp_path / "local",
                           protected_delivery=copy)
    path = "/api/protected-copy/"
    with TestClient(app, base_url=origin) as page:
        assert page.get(path+"entry").status_code == 401
        page.headers.update({"X-App-Session": "test-launch", "Origin": origin})
        nonce = page.get(path+"entry").json()["page"]
        result = page.post(path+"login", json=dict(page=nonce, teacher="A", password="test"))
        ticket = result.json()["ticket"]
        assert page.post(path+"save", json=dict(ticket=ticket, body="稿", expected=0)).status_code == 200
        assert page.post(path+"logout", json=dict(ticket=ticket)).status_code == 200
        assert page.post(path+"read", json=dict(ticket=ticket)).status_code == 403
        with app.state.runtime.session() as db:
            assert db.scalar(text("SELECT count(*) FROM protected_delivery")) == 0
