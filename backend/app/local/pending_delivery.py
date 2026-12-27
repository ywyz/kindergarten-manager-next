"""Opt-in Windows copy. Neither browser cookies nor local launch tokens cross APIs."""
import hashlib
import http.client
import json
import secrets
import threading
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from .daily_plan_service import save_protected_version


def _require(condition):
    if not condition:
        raise HTTPException(403, "COPY_LOCKED")


class GardenConnection:
    """Pinned test origin. Device proof comes from the trusted fixture, never Vue."""

    def __init__(self, origin, device_proof):
        parsed = urlsplit(origin)
        if (parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.scheme not in ("http", "https")
                or origin != f"{parsed.scheme}://127.0.0.1:{parsed.port}" or not device_proof):
            raise ValueError("isolated garden required")
        self.origin = origin
        self.port = parsed.port
        self.connection = (http.client.HTTPSConnection if parsed.scheme == "https"
                           else http.client.HTTPConnection)
        self.device = device_proof
        self.token = ""
        self.guard = ""

    def request(self, path, data=None):
        conn = self.connection("127.0.0.1", self.port, timeout=5)
        try:
            headers = {"Origin": self.origin, "Content-Type": "application/json",
                       "Cookie": f"kg_device={self.device}; kg_session={self.token}",
                       "X-KG-Page": self.guard}
            conn.request("POST" if data is not None else "GET", "/api/web/" + path,
                         None if data is None else json.dumps(data), headers)
            response = conn.getresponse()
            try:
                result = json.loads(response.read())
            except (ValueError, OSError, http.client.HTTPException):
                if response.status in (401, 403):
                    raise HTTPException(response.status, "COPY_LOCKED") from None
                raise
            if not isinstance(result, dict):
                raise HTTPException(response.status if response.status in (401, 403) else 502,
                                    "COPY_LOCKED")
            if response.status != (201 if path == "register" else 200):
                raise HTTPException(response.status, result.get("error", {}).get("code", "ERROR"))
            if path == "login":
                from http.cookies import SimpleCookie
                cookies = SimpleCookie()
                for name, value in response.getheaders():
                    if name.lower() == "set-cookie":
                        cookies.load(value)
                self.token = cookies["kg_session"].value
                self.guard = result["guard"]
            return result
        finally:
            conn.close()


class ProtectedDelivery:
    """Only a live, authenticated binding can open the isolated copy.

    Restart starts locked; no account is inferred from local data. A page gets
    a fresh capability on login, checked again when settling a network result.
    """

    def __init__(self, *, engine, connection, isolated=False):
        if (isolated is not True or engine.dialect.name != "sqlite" or engine.echo
                or not engine.hide_parameters):
            raise ValueError("isolated SQLite copy required")
        self.engine = engine
        self.connection = connection
        self.lock = threading.RLock()
        self.auth = None
        self.ticket = None
        self.scope = None
        self.page = secrets.token_urlsafe(24)

    def _clear(self):
        self.ticket = self.scope = self.auth = None
        self.page = secrets.token_urlsafe(24)
        self.connection.token = self.connection.guard = ""

    def _bound(self, ticket):
        _require(self.ticket and ticket == self.ticket and self.auth)
        if self.auth["expires_at"] <= time.time_ns() // 1_000_000:
            self._clear()
            raise HTTPException(403, "COPY_LOCKED")

    def _rows(self, db):
        return [dict(r) for r in db.execute(text("""SELECT v.local_version,v.body,v.op_no,
            v.baseline,v.content_fp,v.previous_op,d.status,d.result_version,
            d.remote_version,d.remote_body FROM protected_daily_version v
            JOIN protected_delivery d ON d.op_no=v.op_no
            WHERE v.scope=:s ORDER BY v.local_version"""), {"s": self.scope}).mappings()]

    def _snapshot(self):
        with Session(self.engine) as db:
            rows = self._rows(db)
        return dict(ticket=self.ticket, identity=self.auth["identity"], versions=rows,
                    expires_at=self.auth["expires_at"], baseline=self.auth["head"])

    def login(self, data):
        with self.lock:
            _require(self.page == data.get("page"))
            # Consume the page binding before attempting the new identity.
            # An interrupted switch must not leave the old ticket usable.
            self._clear()
            auth = self.connection.request("login", {
                "teacher": data.get("teacher"), "password": data.get("password")})
            _require(auth.get("authenticated") is True and auth.get("boundary") == "kindergarten")
            _require(auth.get("account", auth["identity"]["teacher"]) == data.get("teacher"))
            self.scope = hashlib.sha256(json.dumps([
                auth["slot"], auth["plan_id"], self.connection.origin
            ]).encode()).hexdigest()
            self.auth = auth
            self.ticket = secrets.token_urlsafe(32)
            self._bound(self.ticket)
            try:
                return self._snapshot()
            except Exception:
                self._clear()
                raise

    def save(self, data):
        with self.lock:
            self._bound(data.get("ticket"))
            with Session(self.engine) as db, db.begin():
                save_protected_version(db, scope=self.scope, body=data.get("body"),
                                       expected=data.get("expected"), baseline=self.auth["head"],
                                       op_no=secrets.token_hex(16))
                self._bound(data.get("ticket"))
            return self._snapshot()

    def _delivery_session(self):
        return self.connection.request("session")

    def _transmit(self, row, query):
        auth = self.auth
        op = row["op_no"]
        plan = auth["plan_id"]
        base = row["baseline"]
        current = self._delivery_session()
        _require(all(current[k] == auth[k] for k in ("identity", "guard", "slot", "plan_id")))
        try:
            if query:
                receipt = self.connection.request("pending-operations/" + op)
            else:
                receipt = self.connection.request("daily-plans/versions", dict(
                    identity=auth["identity"], plan_id=plan, key_version=current["key_version"],
                    op_no=op, baseline=base, body=row["body"], content_fp=row["content_fp"]))
        except HTTPException as exc:
            if exc.detail in ("VERSION_CONFLICT", "OP_CONFLICT"):
                head = self._delivery_session()["head"]
                remote = self.connection.request(f"daily-plans/{plan}/versions/{head}")
                _require(remote["plan_id"] == plan and remote["version"] == head)
                return "conflict", None, remote["body"], head
            raise
        expected = dict(status="matched", plan_id=plan, op_no=op, baseline=base,
                        content_fp=row["content_fp"], version=base+1, result_version=base+1)
        if any(receipt.get(k) != v for k, v in expected.items()):
            return "unknown", None, None, None
        self._bound(self.ticket)
        remote = self.connection.request(f"daily-plans/{plan}/versions/{base+1}")
        if remote.get("body") != row["body"] or any(
                remote.get(k) != v for k, v in expected.items()):
            return "unknown", None, None, None
        return "confirmed", base+1, None, None

    def deliver(self, ticket, query):
        with self.lock:
            self._bound(ticket)
            with Session(self.engine) as db, db.begin():
                row = next((r for r in self._rows(db) if r["status"] != "confirmed"), None)
                if not row or row["status"] not in (("unknown",) if query else ("pending", "failed")):
                    raise HTTPException(409, "CHECK_ORIGINAL_OPERATION")
                db.execute(text("UPDATE protected_delivery SET status='unknown' WHERE op_no=:o"),
                           {"o": row["op_no"]})
            # The intent is durable before any network access, even on hard termination.
            try:
                status, result, remote, head = self._transmit(row, query)
            except HTTPException as exc:
                if exc.status_code in (401, 403):
                    self._clear()
                    raise HTTPException(403, "PERSON_DISABLED" if exc.detail == "PERSON_DISABLED"
                                        else "COPY_LOCKED") from None
                status = "failed" if not query and exc.status_code == 422 else "unknown"
                result = remote = head = None
            except (OSError, http.client.HTTPException):
                self.offline = True
                status, result, remote, head = "unknown", None, None, None
            except (ValueError, KeyError):
                status, result, remote, head = "unknown", None, None, None
            self._bound(ticket)
            with Session(self.engine) as db, db.begin():
                db.execute(text("""UPDATE protected_delivery SET status=:status,
                    result_version=:result,remote_body=:remote,remote_version=:head
                    WHERE op_no=:op AND status='unknown'"""),
                    dict(status=status, result=result, remote=remote, head=head, op=row["op_no"]))
            return self._snapshot()

    def logout(self, ticket):
        with self.lock:
            self._bound(ticket)
            try:
                self.connection.request("logout", {})
            finally:
                self._clear()
            return {"locked": True}

    def router(self):
        router = APIRouter(prefix="/api/protected-copy")

        @router.get("/entry")
        def entry():
            with self.lock:
                return {"page": self.page}

        @router.post("/{action}")
        def dispatch(action: str, data: dict):
            ticket = data.get("ticket")
            if action == "login":
                return self.login(data)
            if action == "save":
                return self.save(data)
            if action in ("upload", "lookup"):
                return self.deliver(ticket, action == "lookup")
            if action == "logout":
                return self.logout(ticket)
            if action == "read":
                with self.lock:
                    self._bound(ticket)
                    return self._snapshot()
            raise HTTPException(404)

        return router
