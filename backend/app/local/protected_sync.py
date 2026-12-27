"""Opt-in P2b controller. One trusted device, one protected SQLite root."""
import hashlib
import hmac
import http.client
import json
import re
import secrets
import time

from fastapi import APIRouter, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .daily_plan_service import save_protected_version
from .offline_materials import Materials
from .personal_daily import PersonalDaily, protected, store_input
from .pending_delivery import ProtectedDelivery, _require


def _now():
    return time.time_ns() // 1_000_000


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _check(condition):
    if not condition:
        raise HTTPException(409, "COPY_CHANGED")


class DeviceSync(ProtectedDelivery):
    """No background sender. Each page tick performs at most one delivery.

    seal/open_sealed are supplied by the trusted isolation fixture. Only an
    opaque, authenticated device-bound resume grant may survive the process.
    """

    def __init__(self, *, engine, connection, seal, open_sealed, isolated=False, clock=None):
        super().__init__(engine=engine, connection=connection, isolated=isolated)
        if not callable(seal) or not callable(open_sealed):
            raise ValueError("protected fixture storage required")
        self.seal = seal
        self.open_sealed = open_sealed
        self.owner = None
        self.offline = False
        self.verified = 0
        self.retired = None
        self.closed = False
        self.clock = clock or _now
        self.credentials = None
        self.materials = None
        self.material_error = ""
        self.due = 0
        self._unprotected = set()
        self.personal = None
        self.personal_failed = set()
        self.term = ""

    def _clear(self):
        if self.ticket:
            # One write-only rescue capability for input caught by revocation.
            self.retired = self.ticket, self.scope, self.personal
        self.personal = None
        self.owner = None
        self.term = ""
        self.credentials = self.materials = None
        self.material_error = ""
        super()._clear()

    def _bound(self, ticket):
        _require(self.ticket and ticket == self.ticket and self.auth)
        now = self.clock()
        _require(self.verified <= now < min(self.due, self.auth["expires_at"]))

    def _deadline(self, auth, fallback):
        fields = ("verified_at", "verify_interval_ms", "verify_due_at")
        expiry = auth["expires_at"]
        _require(type(expiry) is int)
        if not any(k in auth for k in fields):
            return fallback, expiry
        _require(all(type(auth.get(k)) is int and auth[k] > 0 for k in fields))
        verified, interval, due = (auth[k] for k in fields)
        _require(due == min(verified + interval, expiry) and verified <= self.clock() < due)
        return verified, due

    def _forget(self):
        self._clear()
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM copy_lease"))

    def shutdown(self):
        with self.lock:
            self.closed = True
            self._clear()
            self.retired = None
            self.engine.dispose()

    def _binding(self):
        return _digest(json.dumps([self.connection.origin, self.connection.device]))

    def _attach(self, auth, verified):
        identity = auth["identity"]
        fields = [identity[k] for k in ("site", "kindergarten", "teacher", "profile_id", "device")]
        _require(all(isinstance(v, str) and v for v in fields))
        _require(auth.get("authenticated") is True and auth.get("boundary") == "kindergarten"
                 and auth.get("device_key_id") is None and auth["expires_at"] > self.clock()
                 and auth["head"] >= 1 and self.connection.guard == auth["guard"])
        self.owner = _digest(json.dumps([self.connection.origin, *fields]))
        # Same scope as the P2.6 journal, including slot (device + full domain).
        self.scope = _digest(json.dumps([auth["slot"], auth["plan_id"], self.connection.origin]))
        self.verified, self.due = self._deadline(auth, verified)
        self.auth = auth
        self.ticket = secrets.token_urlsafe(32)
        self._bound(self.ticket)
        if "verify_due_at" in auth:
            domain = _digest(json.dumps([self.owner, self._binding(), auth.get("account"),
                                         identity["class_id"], identity["editor_generation"], auth["slot"]]))
            if type(auth.get("personal_schema")) is int and auth["personal_schema"] == 1:
                self.personal = PersonalDaily(self, domain)
            ticket = self.ticket
            self.materials = Materials(self.engine, domain, identity["class_id"],
                                       lambda: self._bound(ticket), self.connection.request, self._verify)
        self.retired = None
        self.offline = False

    @staticmethod
    def _verifier(password, salt):
        _require(isinstance(password, str) and 0 < len(password) <= 256)
        return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600000).hex()

    def _remember(self, auth, verified):
        salt, verifier = self.credentials
        grant = json.dumps(dict(binding=self._binding(), auth=auth,
                                salt=salt, verifier=verifier,
                                token=self.connection.token, verified=verified)).encode()
        sealed = self.seal(grant)
        _require(isinstance(sealed, bytes) and sealed and sealed != grant)
        with self.engine.begin() as db:
            db.execute(text("INSERT OR REPLACE INTO copy_lease VALUES (1,:sealed)"), {"sealed": sealed})
            # A check which crossed the previous deadline cannot revive the copy.
            self._bound(self.ticket)

    def _open(self, action, data):
        _require(self.page == data.get("page"))
        self._clear()
        if action == "login":
            auth = self.connection.request("login", dict(teacher=data.get("teacher"),
                                                          password=data.get("password")))
            with self.engine.begin() as db:
                db.execute(text("DELETE FROM copy_lease"))
            _require(auth.get("account", auth["identity"]["teacher"]) == data.get("teacher"))
            self._attach(auth, self.clock())
            salt = secrets.token_hex(16)
            self.credentials = salt, self._verifier(data.get("password"), salt)
            self._remember(auth, self.verified)
        else:
            with self.engine.connect() as db:
                blob = db.scalar(text("SELECT sealed FROM copy_lease WHERE id=1"))
            _require(blob)
            try:
                grant = json.loads(self.open_sealed(blob))
            except Exception:
                raise HTTPException(403, "COPY_LOCKED") from None
            auth = grant["auth"]
            _require(grant["binding"] == self._binding() and grant["verified"] <= self.clock()
                     and auth.get("account", auth["identity"]["teacher"]) == data.get("teacher")
                     and hmac.compare_digest(grant["verifier"],
                                             self._verifier(data.get("password"), grant["salt"])))
            self.connection.token = grant["token"]
            self.connection.guard = auth["guard"]
            self.credentials = grant["salt"], grant["verifier"]
            self._attach(auth, grant["verified"])
        return self._sync("receive")

    def _choice(self, db):
        row = db.execute(text("SELECT mode,revision FROM copy_choice WHERE owner=:o"),
                         {"o": self.owner}).first()
        return tuple(row) if row else ("unset", 0)

    def _received(self, db):
        return db.execute(text("SELECT * FROM copy_received WHERE scope=:s"),
                          {"s": self.scope}).mappings().first()

    def _draft(self, db):
        return db.execute(text("SELECT * FROM copy_input WHERE scope=:s"),
                          {"s": self.scope}).mappings().first()

    def _prepare(self, **kwargs):
        try:
            self.material_error = self.materials.prepare(**kwargs)
        except HTTPException as exc:
            if exc.status_code in (401, 403):
                raise
            self.material_error = {404: "missing", 409: "changed"}.get(exc.status_code, "unavailable")
        except (OSError, http.client.HTTPException):
            self.offline = True
            self.material_error = "offline"
        except SQLAlchemyError:
            self.material_error = "disk"
        except (TypeError, AttributeError, KeyError, ValueError):
            self.material_error = "invalid"
        self._bound(self.ticket)

    def _materials_action(self, action, data):
        state = self._snapshot()
        term, item = data.get("term_id", ""), data.get("item", "")
        manifest = data.get("manifest_id", "")
        _check(self.materials and state["mode"] in ("manual", "auto") and
               data.get("revision") == state["revision"] and
               all(isinstance(x, str) for x in (term, item, manifest)))
        if term:
            _check(state["materials"] and term in {t["term_id"] for t in state["materials"]["terms"]})
        if action == "open-item":
            _check(item and term and manifest)
            result = self._snapshot(term=term, item=item, manifest=manifest)
            _check(result["materials"] and "opened" in result["materials"])
            return result
        if action in ("fetch", "prepare"):
            _check(term and manifest and state["materials"] and
                   state["materials"]["term_id"] == term and state["materials"].get("manifest_id") == manifest)
            _check(bool(item) if action == "fetch" else data.get("confirm") is True and not item)
        self.term = term
        if action == "catalog" and data.get("local_only") is True:
            self.material_error = ""
            return self._snapshot()
        try:
            self._verify()
            if state["next_status"] == "unknown":
                state = self.deliver(self.ticket, True)
                if state["next_status"] == "unknown":
                    self.material_error = "unresolved"
                    return self._snapshot()
            if self.personal and not self.personal.resolve():
                self.material_error = "unresolved"
                return self._snapshot()
            self._prepare(term=term, item=item, manifest=manifest, catalog=action == "catalog")
        except (OSError, http.client.HTTPException):
            self.offline = True
            self.material_error = "offline"
        return self._snapshot()

    def _snapshot(self, *, term=None, item="", manifest=""):
        self._bound(self.ticket)
        with Session(self.engine) as db:
            mode, revision = self._choice(db)
            rows = self._rows(db)
            received = self._received(db)
            draft = self._draft(db)
        pending = [v for v in rows if v["status"] != "confirmed"]
        online_copy = mode in ("auto", "manual")
        version = received["version"] if received else 0
        body = received["body"] if received else ""
        if rows and (pending or (rows[-1]["result_version"] or 0) >= version):
            body = rows[-1]["body"]
            if not pending:
                version = rows[-1]["result_version"]
        if not version and rows:
            version = rows[0]["baseline"]
        materials = None
        if online_copy and self.materials:
            try:
                materials = self.materials.view(self.term if term is None else term, item, manifest)
            except HTTPException as exc:
                if exc.status_code != 409 or term is not None:
                    raise
                self.term = ""
                self.material_error = "changed"
            except SQLAlchemyError:
                self.material_error = "disk"
            except (TypeError, AttributeError, KeyError, ValueError):
                self.material_error = "invalid"
        self._bound(self.ticket)
        return dict(ticket=self.ticket, identity=self.auth["identity"], mode=mode,
                    materials=materials, material_error=self.material_error if online_copy else "",
                    **({"personal_schema": 1} if self.personal and online_copy else {}),
                    materials_enabled=bool(self.materials and online_copy),
                    verify_due_at=self.due, verify_interval_ms=self.auth.get("verify_interval_ms"),
                    revision=revision, pending=len(pending), offline=self.offline,
                    verified_at=self.verified, expires_at=self.auth["expires_at"],
                    received_at=received["received_at"] if received else None,
                    baseline=version, ready=online_copy and version > 0,
                    versions=rows if online_copy else [], body=body if online_copy else "",
                    draft=draft["body"] if draft and online_copy else None,
                    next_status=pending[0]["status"] if pending else None)

    def _choose(self, data):
        mode = data.get("mode")
        _check(mode in ("auto", "manual", "local") and data.get("confirm") is True)
        with Session(self.engine) as db, db.begin():
            old, revision = self._choice(db)
            pending = [v for v in self._rows(db) if v["status"] != "confirmed"]
            _check(data.get("revision") == revision and data.get("pending") == len(pending)
                   and not self._draft(db) and data.get("next_status") ==
                   (pending[0]["status"] if pending else None))
            if old != mode:
                if self.materials:
                    owner = self.materials.owner
                    _check(not protected(db.connection(), owner) and not any(k[0] == owner for k in self.personal_failed))
                self.term = ""
                db.execute(text("""INSERT INTO copy_choice VALUES (:o,:m,:r)
                    ON CONFLICT(owner) DO UPDATE SET mode=excluded.mode,revision=excluded.revision"""),
                           {"o": self.owner, "m": mode, "r": revision+1})
            self._bound(data["ticket"])
        return self._sync("receive")

    def _write(self, data, stage=False):
        # Even a failed initial read can leave new input only in the renderer.
        if isinstance(data.get("body"), str):
            self._unprotected.add(self.scope)
        state = self._snapshot()
        body = data.get("body")
        rows = state["versions"]
        _check(state["ready"] and isinstance(body, str) and len(body) <= 100000
               and data.get("expected") == (rows[-1]["local_version"] if rows else 0)
               and data.get("baseline") == state["baseline"])
        with Session(self.engine) as db, db.begin():
            if stage and body != state["body"]:
                self._store_input(db, self.scope, data)
            else:
                if not stage:
                    _check(bool(body))
                    save_protected_version(db, scope=self.scope, expected=data["expected"],
                                           baseline=state["baseline"], body=body,
                                           op_no=secrets.token_hex(16), received=True)
                db.execute(text("DELETE FROM copy_input WHERE scope=:s"), {"s": self.scope})
            self._bound(data["ticket"])
        self._unprotected.discard(self.scope)
        return self._snapshot()

    @staticmethod
    def _store_input(db, scope, data):
        db.execute(text("""INSERT OR REPLACE INTO copy_input VALUES (:s,:e,:v,:b)"""),
                   dict(s=scope, e=data["expected"], v=data["baseline"], b=data["body"]))

    def _rescue(self, data):
        # No readback or delivery after withdrawal, even if the old page survives.
        ticket = data.get("ticket")
        scope = self.scope if ticket and ticket == self.ticket else (
            self.retired[1] if self.retired and self.retired[0] == ticket else None)
        _require(scope and isinstance(data.get("body"), str) and len(data["body"]) <= 100000)
        personal = self.personal if self.ticket else self.retired[2]
        extra = data.get("personal")
        if extra is not None:
            _require(personal and isinstance(extra, dict) and extra.get("date") != personal.work)
        self._unprotected.add(scope)
        # Rescue is terminal even if the renderer locked before the server clock.
        if self.ticket:
            self._clear()
        with Session(self.engine) as db, db.begin():
            db.execute(text("DELETE FROM copy_lease"))
            if extra is not None:
                job = db.execute(text("SELECT body,baseline FROM personal_job WHERE owner=:o AND day=:d ORDER BY rowid DESC LIMIT 1"),
                                 {"o": personal.owner, "d": extra.get("date")}).first()
                if not job or tuple(job) != (extra.get("body"), extra.get("baseline")):
                    store_input(db.connection(), personal.owner, extra)
            last = db.execute(text("""SELECT local_version,body FROM protected_daily_version
                WHERE scope=:s ORDER BY local_version DESC LIMIT 1"""), {"s": scope}).first()
            if not (extra is not None and data.get("personal_only") is True) and not (last and last[0] == data["expected"]+1 and last[1] == data["body"]):
                _check(data["expected"] == (last[0] if last else 0))
                self._store_input(db, scope, data)
        if extra is not None:
            self.personal_failed.discard((personal.owner, extra["date"]))
        self._unprotected.discard(scope)
        self.retired = None
        return {"protected": True}

    def _delivery_session(self):
        return self._verify()

    def _verify(self):
        self._bound(self.ticket)
        current = self.connection.request("session")
        _require(isinstance(current, dict) and current.get("authenticated") is True and current.get("boundary") == "kindergarten"
                 and all(current.get(k) == self.auth.get(k) for k in
                         ("identity", "account", "slot", "plan_id", "guard", "expires_at",
                          "device_key_id", "key_version")) and type(current.get("head")) is int and current["head"] >= 1)
        self._bound(self.ticket)
        if self.personal:
            _require(type(current.get("personal_schema")) is int and current["personal_schema"] == 1)
        verified, due = self._deadline(current, self.clock())
        _require(verified >= self.verified)
        if self.materials:
            _require("verify_due_at" in current)
            if verified != self.verified or due != self.due:
                self._remember(current, verified)
            self._bound(self.ticket)
            self.auth = current
        elif "verify_due_at" in current:
            # A legacy grant must be upgraded by a fresh authenticated login.
            raise HTTPException(403, "COPY_LOCKED")
        self.verified, self.due = verified, due
        self._bound(self.ticket)
        self.offline = False
        return current

    def _receive(self, current):
        plan, head = current["plan_id"], current["head"]
        with Session(self.engine) as db:
            received = self._received(db)
            if received and received["version"] == head:
                return
            _check(not received or head > received["version"])
        result = self.connection.request(f"daily-plans/{plan}/versions/{head}")
        body = result.get("body")
        _check(result.get("status") == "matched" and result.get("plan_id") == plan
               and result.get("version") == result.get("result_version") == head
               and isinstance(body, str) and result.get("content_fp") == _digest(body))
        self._bound(self.ticket)
        if self.materials:
            _check(self._verify()["head"] == head)
        with Session(self.engine) as db, db.begin():
            pending = next((r for r in self._rows(db) if r["status"] != "confirmed"), None)
            if pending and pending["baseline"] != head:
                if pending["status"] in ("pending", "failed"):
                    db.execute(text("""UPDATE protected_delivery SET status='conflict',
                        remote_body=:b,remote_version=:v WHERE op_no=:o"""),
                               dict(b=body, v=head, o=pending["op_no"]))
                return
            db.execute(text("INSERT OR REPLACE INTO copy_received VALUES (:s,:v,:b,:f,:t)"),
                       dict(s=self.scope, v=head, b=body, f=result["content_fp"], t=self.clock()))
            self._bound(self.ticket)

    def _sync(self, action):
        try:
            current = self._verify()
            state = self._snapshot()
            if state["mode"] not in ("manual", "auto"):
                _check(action in ("receive", "sync", "verify"))
                return state
            if state["next_status"] == "unknown":
                _check(action != "upload")
                state = self.deliver(self.ticket, True)
                if state["next_status"] == "unknown" or action == "lookup":
                    return state
                current = self._verify()
                if action != "verify":
                    action = "receive"
            if self.personal and not self.personal.resolve():
                return self._snapshot()
            _check(action != "lookup")
            if action != "verify" and state["draft"] is None:
                self._receive(current)
            if self.materials:
                self._prepare(automatic=True)
            state = self._snapshot()
            if action == "verify" or state["draft"] is not None or self.offline:
                _check(action in ("receive", "sync", "verify") or (action == "upload" and self.offline))
                return state
            if action == "upload" and state["next_status"] in ("pending", "failed"):
                return self.deliver(self.ticket, False)
            if action == "sync" and state["mode"] == "auto" and self.personal:
                self.personal.automatic()
                state = self._snapshot()
                if not self.personal.resolve():
                    return state
            if action == "sync" and state["mode"] == "auto" and state["next_status"] == "pending":
                return self.deliver(self.ticket, False)
            return state
        except HTTPException as exc:
            if exc.status_code == 507 or not 500 <= exc.status_code < 600:
                raise
        except (OSError, http.client.HTTPException):
            pass
        self.offline = True
        return self._snapshot()

    def _clear_target(self, db):
        # Check the durable binding too: another host may have replaced this lease.
        blob = db.scalar(text("SELECT sealed FROM copy_lease WHERE id=1"))
        _require(blob)
        try:
            lease = json.loads(self.open_sealed(blob))
            auth = lease["auth"]
            valid = (lease["binding"] == self._binding() and lease["token"] == self.connection.token
                     and auth["guard"] == self.connection.guard and all(
                         auth.get(k) == self.auth.get(k) for k in ("identity", "account", "slot",
                         "guard", "plan_id", "device_key_id", "key_version", "expires_at", "verify_due_at")))
        except Exception:
            raise HTTPException(403, "COPY_LOCKED") from None
        _require(valid)
        identity = auth["identity"]
        # Stable through a fresh login on this device. A login generation is
        # instead part of the decision fingerprint, never a reusable capability.
        return _digest(json.dumps([self.owner, self._binding(), self.scope, auth.get("account"),
                                   identity["class_id"], identity["editor_generation"]]))

    def _clear_state(self, db, revision):
        mode, actual = self._choice(db)
        _check(mode in ("manual", "auto") and type(revision) is int and revision == actual)
        _check(self.scope not in self._unprotected and self._draft(db) is None)
        versions = db.execute(text("""SELECT v.local_version,v.op_no,v.content_fp,
            d.status,d.result_version FROM protected_daily_version v
            LEFT JOIN protected_delivery d ON d.op_no=v.op_no
            WHERE v.scope=:s ORDER BY v.local_version"""), {"s": self.scope}).all()
        _check(all(v.status == "confirmed" and v.result_version for v in versions))
        received = self._received(db)
        _check(received or versions)
        state = ["copy", True, mode, revision, self.auth["identity"]["session_generation"],
                 self.auth["guard"], [tuple(v) for v in versions],
                 [received["version"], received["content_fp"]] if received else None]
        if self.materials:
            owner = self.materials.owner
            _check(not protected(db, owner) and not any(k[0] == owner for k in self.personal_failed))
            # Empty personal tables must not change a P2c fingerprint.
            for sql in ("SELECT position,document FROM personal_event WHERE owner=:o ORDER BY position",
                        "SELECT op,receipt FROM personal_job WHERE owner=:o ORDER BY op"):
                extra = [tuple(r) for r in db.execute(text(sql), {"o": owner})]
                if extra:
                    state.append(extra)
            for sql in ("SELECT term,digest FROM copy_manifest WHERE owner=:o ORDER BY term",
                        "SELECT term,item,digest FROM copy_material WHERE owner=:o ORDER BY term,item,digest"):
                state.append([tuple(r) for r in db.execute(text(sql), {"o": self.materials.owner})])
        return _digest(json.dumps(state))

    def _clear_permission(self, data, history):
        ticket = data["ticket"]
        self._bound(ticket)
        request = data.get("request_id")
        fields = {"ticket", "scope", "request_id", "revision"}
        if not history:
            fields.add("confirm")
            _check(data.get("confirm") is True)
        _check(data.keys() <= fields and data.get("scope") == "copy" and isinstance(request, str)
               and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request))
        with self.engine.begin() as db:
            # SQLite legacy transaction mode does not begin on SELECT. Reserve
            # the writer before validating; lookup never takes a write lock.
            if not db.connection.driver_connection.in_transaction:
                db.exec_driver_sql("BEGIN" if history else "BEGIN IMMEDIATE")
            target = self._clear_target(db)
            args = dict(t=target, r=request)
            row = db.execute(text("""SELECT fingerprint,decided_at FROM copy_clear_permission
                WHERE target=:t AND request_id=:r"""), args).first()
            if history:
                if not row:
                    raise HTTPException(404, "NOT_FOUND")
                decided = row.decided_at
            else:
                # Replays run all checks even if the caller lost an earlier reply.
                fingerprint = self._clear_state(db, data.get("revision"))
                if row:
                    _check(row.fingerprint == fingerprint)
                    decided = row.decided_at
                else:
                    decided = self.clock()
                    db.execute(text("""INSERT INTO copy_clear_permission
                        (target,request_id,fingerprint,decided_at) VALUES (:t,:r,:f,:at)"""),
                               dict(args, f=fingerprint, at=decided))
            self._bound(ticket)
        self._bound(ticket)
        return dict(scope="copy", request_id=request, decided_at=decided, historical=history,
                    original_authorized=True, authorized=not history, completed=False)

    def dispatch(self, action, data):
        with self.lock:
            if action == "rescue":
                try:
                    return self._rescue(data)
                except SQLAlchemyError:
                    raise HTTPException(507, "COPY_STORAGE") from None
            _require(not self.closed)
            opening = action in ("login", "resume")
            if not opening:
                # Reject stale callers without touching the current user's lease.
                _require(self.ticket and data.get("ticket") == self.ticket)
            else:
                _require(self.page == data.get("page"))
            # Local decision only. Even a denied lookup must not log out,
            # change the lease or trigger any network side effect.
            if action in ("clear-permission", "clear-receipt"):
                try:
                    return self._clear_permission(data, action == "clear-receipt")
                except SQLAlchemyError:
                    raise HTTPException(507, "COPY_STORAGE") from None
            try:
                if opening:
                    return self._open(action, data)
                self._bound(data["ticket"])
                if action.startswith("personal-"):
                    _require(self.personal)
                    writing = action in ("personal-stage", "personal-save") and isinstance(data.get("date"), str)
                    key = self.personal.owner, data.get("date")
                    try:
                        result = self.personal.run(action, data)
                    except SQLAlchemyError:
                        if writing:
                            self.personal_failed.add(key)
                        raise
                    if writing:
                        self.personal_failed.discard(key)
                    self._bound(data["ticket"])
                    return dict(result, ticket=self.ticket, revision=data["revision"], verified_at=self.verified,
                                verify_due_at=self.due, expires_at=self.auth["expires_at"])
                if action == "logout":
                    # A crash or timeout during remote revocation cannot restore
                    # the local grant on next startup.
                    with self.engine.begin() as db:
                        db.execute(text("DELETE FROM copy_lease"))
                    try:
                        self.connection.request("logout", {})
                    finally:
                        self._clear()
                        self.retired = None
                    return {"locked": True}
                if action in ("catalog", "fetch", "prepare", "open-item"):
                    return self._materials_action(action, data)
                if action == "choose":
                    return self._choose(data)
                if action in ("save", "stage"):
                    return self._write(data, action == "stage")
                if action in ("sync", "lookup", "upload", "verify"):
                    _check(data.get("revision") == self._snapshot()["revision"])
                    state = self._sync(action)
                    if self.personal and self.personal.selected and state.get("personal_schema") == 1:
                        state.update(verified_at=self.verified, verify_due_at=self.due, offline=self.offline)
                        state["personal_view"] = self.personal.view(self.personal.selected)
                    return state
                if action == "read":
                    return self._snapshot()
                raise HTTPException(404)
            except HTTPException as exc:
                if self.personal and exc.status_code == 409 and exc.detail == "GRANT_CHANGED":
                    self._forget()
                    raise HTTPException(403, "COPY_LOCKED") from None
                if exc.status_code in (401, 403) and not (
                        action == "resume" and not self.ticket and not self.connection.token):
                    try:
                        self._forget()
                    except SQLAlchemyError:
                        # Never turn an authorization refusal into a retryable network error.
                        self.closed = True
                elif opening:
                    self._clear()
                raise
            except SQLAlchemyError:
                if opening:
                    self._clear()
                raise HTTPException(507, "COPY_STORAGE") from None
            except Exception:
                if opening:
                    self._clear()
                raise

    def router(self):
        router = APIRouter(prefix="/api/protected-copy")

        @router.get("/entry")
        def entry():
            with self.lock:
                _require(not self.closed)
                return {"page": self.page}

        @router.post("/identity/{action}")
        def identity(action: str, data: dict):
            path = {"register": "register", "status": "me/status", "class": "me/class"}.get(action)
            if not path:
                raise HTTPException(404)
            with self.lock:
                if self.auth and self.due <= self.clock():
                    self._forget()
                _require(not self.closed and not self.ticket)
                return self.connection.request(path, data)

        @router.post("/{action}")
        def dispatch(action: str, data: dict):
            return self.dispatch(action, data)

        return router
