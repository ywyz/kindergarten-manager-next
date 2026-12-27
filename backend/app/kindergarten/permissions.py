"""P3.3 permission decisions and separated-operation receipts.

Every decision is computed server-side from the authenticated session, the
live class relation and explicit role grants; clients never supply identity,
role or ownership.  Personal kinds (record, history, attachment, receipt,
task, export) are owner-only; shared content is limited to valid
same-garden same-class members; the garden admin has no default personal
content right; the designated checker reads only actively submitted daily
and weekly snapshots (no photos, drafts or private tasks).  The separated
operation routes only record an idempotent authorization receipt for the
self-scoped local or online operation and never clear or delete anything.
"""

import hmac
import json
import re
import secrets

from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response

from . import identity
from .db import one, run
from .security import authenticate, digest, now, require, verifier

ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
PERSONAL_KINDS = ("record", "history", "attachment", "receipt", "task", "export")
INSPECT_KINDS = ("daily", "weekly")
OP_SCOPES = {"clear_local": "local", "online_delete": "online"}


def _valid_id(value):
    return isinstance(value, str) and bool(ID_PATTERN.fullmatch(value))


def _password_ok(stored, password):
    return (bool(stored) and type(password) is str and len(password) <= 256
            and hmac.compare_digest(stored, verifier(password, stored[:32])))


def provision_inspector(conn, inspector_id, password, *, site, kindergarten):
    """Trusted preset only: one designated checker of one garden."""
    run(conn, "INSERT INTO kg_inspector VALUES (:i,:s,:k,:v,1)",
        i=inspector_id, s=site, k=kindergarten, v=verifier(password))


def grant_inspector(conn, inspector_id, *, teacher, kind):
    """Trusted preset only: one explicit teacher/kind scope for a checker."""
    require(kind in INSPECT_KINDS, 422, "INVALID_INPUT")
    run(conn, "INSERT INTO kg_inspector_grant VALUES (:i,:t,:k)",
        i=inspector_id, t=teacher, k=kind)


def provision_submission(conn, submission_id, *, teacher, kind, version, body):
    """Trusted preset only: one actively submitted daily/weekly snapshot."""
    require(_valid_id(submission_id) and kind in INSPECT_KINDS
            and type(version) is int and version >= 1
            and type(body) is str and 0 < len(body) <= 100000,
            422, "INVALID_INPUT")
    fp = digest(body)
    size = len(body.encode("utf-8"))
    run(conn, "INSERT INTO kg_submission VALUES (:i,:t,:k,:v,:f,:s,:b,:at)",
        i=submission_id, t=teacher, k=kind, v=version, f=fp, s=size, b=body,
        at=now())
    return {"submission_id": submission_id, "teacher": teacher, "kind": kind,
            "version": version, "content_fp": fp, "size": size}


def personal_allowed(ident, row):
    """Owner-only personal content decision (never by display name)."""
    return bool(ident.get("teacher")) and row["teacher"] == ident["teacher"]


def shared_allowed(ident, row):
    """Same-garden same-class valid member decision."""
    return (ident["site"] == row["site"]
            and ident["kindergarten"] == row["kindergarten"]
            and ident["class_id"] == row["class_id"])


def admin_can_read_personal(*_args, **_kwargs):
    """The garden admin has no default personal-content right."""
    return False


def inspector_login(conn, data):
    require(type(data) is dict and set(data) == {"inspector_id", "password"}
            and _valid_id(data.get("inspector_id"))
            and type(data.get("password")) is str
            and len(data["password"]) <= 256, 401, "INVALID_CREDENTIALS")
    row = one(conn, "SELECT * FROM kg_inspector WHERE inspector_id=:i FOR UPDATE",
              i=data["inspector_id"])
    require(row and row["active"]
            and _password_ok(row["verifier"], data["password"]),
            401, "INVALID_CREDENTIALS")
    token = secrets.token_urlsafe(32)
    run(conn, "INSERT INTO kg_inspector_session VALUES (:h,:i,:e,0)",
        h=digest(token), i=row["inspector_id"], e=now() + 8 * 3600000)
    return token


def require_inspector(conn, request):
    token = request.cookies.get("kg_inspector", "")
    require(token, 401, "INSPECTOR_REQUIRED")
    row = one(conn, """SELECT s.*, i.site, i.kindergarten,
        i.active AS inspector_active FROM kg_inspector_session s
        JOIN kg_inspector i ON i.inspector_id=s.inspector_id
        WHERE s.token_hash=:h""", h=digest(token))
    require(row and not row["revoked"] and row["expires_at"] > now()
            and row["inspector_active"], 401, "INSPECTOR_REQUIRED")
    return row


def _op_content(*parts):
    return digest(json.dumps(list(parts), sort_keys=True))


def _receipt_view(row, replayed=False):
    return {"request_id": row["request_id"], "action": row["action"],
            "subject": row["subject"], "scope": row["scope"],
            "content_fp": row["content_fp"],
            "authorized": bool(row["authorized"]),
            "completed": bool(row["completed"]),
            "detail": row["detail"], "at": int(row["at"]),
            "replayed": replayed}


def _subject_valid(conn, checker, teacher):
    """Re-check every read: valid active teacher in the checker's own
    garden, active linked account and live class membership.  A revoked or
    exited relation never falls back to the frozen preset class, and a
    drifted garden relation refuses."""

    person = one(conn, "SELECT site, kindergarten, active FROM kg_person "
                       "WHERE teacher=:t", t=teacher)
    if person is None or not person["active"]:
        return False
    if (person["site"] != checker["site"]
            or person["kindergarten"] != checker["kindergarten"]):
        return False
    account = one(conn, "SELECT account, status FROM kg_account "
                        "WHERE teacher=:t", t=teacher)
    if account is not None:
        if account["status"] != "active":
            return False
        member = one(conn, "SELECT class_id FROM kg_membership "
                           "WHERE account=:a", a=account["account"])
        if member is None:
            return False
    return True


def record_online_delete(conn, auth, request_id, profile_id, confirm):
    """Independent explicit self-scoped online-delete authorization receipt.

    Never deletes, clears or unbinds anything: authorized and completed are
    separate and completed is always False.  The confirmed profile must be
    the caller's own profile bound to the authenticated identity; the
    detail names the scope and what a future execution would do (revoke
    sessions, block the old queue, keep colleagues and shared history).
    """

    ident = auth["identity"]
    subject = ident["teacher"]
    require(profile_id == ident["profile_id"], 403, "PERMISSION_DENIED")
    require(confirm is True, 422, "CONFIRM_REQUIRED")
    scope = "online"
    fp = _op_content("online_delete", subject, scope, profile_id, True)
    row = one(conn, "SELECT * FROM kg_action_receipt "
                    "WHERE request_id=:r FOR UPDATE", r=request_id)
    if row is not None:
        require(row["action"] == "online_delete" and row["subject"] == subject
                and row["scope"] == scope and row["content_fp"] == fp,
                409, "RECEIPT_CONFLICT")
        return _receipt_view(row, replayed=True)
    sessions = one(conn, """SELECT COUNT(*) AS n FROM kg_session
        WHERE revoked=0 AND slot IN (SELECT slot FROM kg_scope
        WHERE teacher=:t)""", t=subject)
    detail = ("authorization_only;on_execute=revoke_sessions,"
              "block_old_queue,keep_colleagues_shared_history;"
              "sessions_pending=%d;profile=%s"
              % (int(sessions["n"]), profile_id))
    detail = detail[:255]
    at = now()
    run(conn, "INSERT INTO kg_action_receipt VALUES "
        "(:r,:a,:s,:sc,:f,1,0,:d,:at)",
        r=request_id, a="online_delete", s=subject, sc=scope, f=fp,
        d=detail, at=at)
    return {"request_id": request_id, "action": "online_delete",
            "subject": subject, "scope": scope, "content_fp": fp,
            "authorized": True, "completed": False, "detail": detail,
            "at": at, "replayed": False}


def logout_receipt(conn, auth, data, token_hash):
    """Optional completed receipt for one device exit.

    The fingerprint binds this exact original session (token hash, device,
    session generation) and the stable teacher, so reusing the same
    request id from a new login or another device refuses with 409 before
    anything is revoked.  A matching replay returns the stored receipt and
    revokes nothing.  No cookie, guard or device proof is stored or
    returned.  Returns (receipt, should_revoke).
    """

    require(type(data) is dict and set(data) == {"request_id"}
            and _valid_id(data.get("request_id")), 422, "INVALID_INPUT")
    ident = auth["identity"]
    subject = ident["teacher"]
    scope = "session"
    fp = _op_content("logout", subject, scope, token_hash,
                     ident["device"], int(ident["session_generation"]))
    request_id = data["request_id"]
    row = one(conn, "SELECT * FROM kg_action_receipt "
                    "WHERE request_id=:r FOR UPDATE", r=request_id)
    if row is not None:
        require(row["action"] == "logout" and row["subject"] == subject
                and row["scope"] == scope and row["content_fp"] == fp,
                409, "RECEIPT_CONFLICT")
        return _receipt_view(row, replayed=True), False
    at = now()
    run(conn, "INSERT INTO kg_action_receipt VALUES "
        "(:r,'logout',:s,:sc,:f,1,1,:d,:at)",
        r=request_id, s=subject, sc=scope, f=fp, d="exit_completed", at=at)
    return {"request_id": request_id, "action": "logout", "subject": subject,
            "scope": scope, "content_fp": fp, "authorized": True,
            "completed": True, "detail": "exit_completed", "at": at,
            "replayed": False}, True


def register_routes(app, engine, origin):
    def check(conn, request):
        return identity.attach_account(authenticate(
            conn, request.cookies.get("kg_session", ""),
            request.cookies.get("kg_device", ""),
            request.headers.get("x-kg-page", ""),
            class_of=identity.member_lookup(conn)), conn)

    @app.get("/api/web/perm/objects/{object_id}")
    def read_object(request: Request, object_id: str):
        with engine.begin() as conn:
            ident = check(conn, request)["identity"]
            require(_valid_id(object_id), 422, "INVALID_INPUT")
            row = one(conn, "SELECT * FROM kg_object WHERE object_id=:i",
                      i=object_id)
            require(row is not None, 404, "OBJECT_NOT_FOUND")
            require(personal_allowed(ident, row), 403, "PERMISSION_DENIED")
            return {"object_id": row["object_id"], "kind": row["kind"],
                    "version": int(row["version"]), "body": row["body"],
                    "content_fp": row["content_fp"], "size": int(row["size"])}

    @app.post("/api/web/perm/objects/{object_id}")
    def write_object(request: Request, object_id: str, data: dict):
        require(_valid_id(object_id) and type(data) is dict
                and set(data) == {"kind", "body"}, 422, "INVALID_INPUT")
        require(data["kind"] in PERSONAL_KINDS and type(data["body"]) is str
                and 0 < len(data["body"]) <= 100000, 422, "INVALID_INPUT")
        with engine.begin() as conn:
            ident = check(conn, request)["identity"]
            row = one(conn, "SELECT * FROM kg_object WHERE object_id=:i "
                            "FOR UPDATE", i=object_id)
            fp = digest(data["body"])
            size = len(data["body"].encode("utf-8"))
            if row is not None:
                require(personal_allowed(ident, row), 403, "PERMISSION_DENIED")
                require(row["kind"] == data["kind"], 409, "KIND_CONFLICT")
                version = int(row["version"]) + 1
                run(conn, "UPDATE kg_object SET version=:v, content_fp=:f, "
                    "size=:s, body=:b WHERE object_id=:i",
                    v=version, f=fp, s=size, b=data["body"], i=object_id)
            else:
                version = 1
                run(conn, "INSERT INTO kg_object VALUES (:i,:t,:k,:v,:f,:s,:b)",
                    i=object_id, t=ident["teacher"], k=data["kind"],
                    v=version, f=fp, s=size, b=data["body"])
            return {"object_id": object_id, "kind": data["kind"],
                    "teacher": ident["teacher"], "version": version,
                    "content_fp": fp, "size": size}

    @app.post("/api/web/perm/objects/{object_id}/export")
    def export_object(request: Request, object_id: str):
        with engine.begin() as conn:
            ident = check(conn, request)["identity"]
            require(_valid_id(object_id), 422, "INVALID_INPUT")
            row = one(conn, "SELECT * FROM kg_object WHERE object_id=:i",
                      i=object_id)
            require(row is not None, 404, "OBJECT_NOT_FOUND")
            require(personal_allowed(ident, row), 403, "PERMISSION_DENIED")
            return {"object_id": row["object_id"], "kind": row["kind"],
                    "version": int(row["version"]),
                    "content_fp": row["content_fp"],
                    "size": int(row["size"]), "exported": True}

    @app.get("/api/web/perm/shared/{item_id}")
    def read_shared(request: Request, item_id: str):
        with engine.begin() as conn:
            ident = check(conn, request)["identity"]
            require(_valid_id(item_id), 422, "INVALID_INPUT")
            row = one(conn, "SELECT * FROM kg_shared_item WHERE item_id=:i",
                      i=item_id)
            require(row is not None, 404, "ITEM_NOT_FOUND")
            require(shared_allowed(ident, row), 403, "PERMISSION_DENIED")
            return {"item_id": row["item_id"], "class_id": row["class_id"],
                    "teacher": row["teacher"],
                    "version": int(row["version"]), "body": row["body"],
                    "content_fp": row["content_fp"], "size": int(row["size"])}

    @app.post("/api/web/perm/shared/{item_id}")
    def write_shared(request: Request, item_id: str, data: dict):
        require(_valid_id(item_id) and type(data) is dict
                and set(data) == {"body"} and type(data["body"]) is str
                and 0 < len(data["body"]) <= 100000, 422, "INVALID_INPUT")
        with engine.begin() as conn:
            ident = check(conn, request)["identity"]
            row = one(conn, "SELECT * FROM kg_shared_item WHERE item_id=:i "
                            "FOR UPDATE", i=item_id)
            fp = digest(data["body"])
            size = len(data["body"].encode("utf-8"))
            if row is not None:
                require(shared_allowed(ident, row), 403, "PERMISSION_DENIED")
                version = int(row["version"]) + 1
                run(conn, "UPDATE kg_shared_item SET version=:v, "
                    "content_fp=:f, size=:s, body=:b WHERE item_id=:i",
                    v=version, f=fp, s=size, b=data["body"], i=item_id)
            else:
                version = 1
                run(conn, "INSERT INTO kg_shared_item VALUES "
                    "(:i,:s,:k,:c,:t,:v,:f,:sz,:b)",
                    i=item_id, s=ident["site"], k=ident["kindergarten"],
                    c=ident["class_id"], t=ident["teacher"], v=version,
                    f=fp, sz=size, b=data["body"])
            return {"item_id": item_id, "class_id": ident["class_id"],
                    "teacher": ident["teacher"], "version": version,
                    "content_fp": fp, "size": size}

    @app.post("/api/web/inspector/login")
    def inspector_sign_in(response: Response, data: dict):
        with engine.begin() as conn:
            token = inspector_login(conn, data)
        response.set_cookie(
            "kg_inspector", token, secure=urlsplit(origin).scheme == "https",
            httponly=True, samesite="strict", path="/api/web")
        return {"authenticated": True, "boundary": "kindergarten-inspector"}

    @app.get("/api/web/inspect/submissions/{submission_id}")
    def read_submission(request: Request, submission_id: str):
        with engine.begin() as conn:
            checker = require_inspector(conn, request)
            require(_valid_id(submission_id), 422, "INVALID_INPUT")
            row = one(conn, "SELECT * FROM kg_submission WHERE submission_id=:i",
                      i=submission_id)
            require(row is not None, 404, "SUBMISSION_NOT_FOUND")
            granted = one(conn, """SELECT 1 AS ok FROM kg_inspector_grant
                WHERE inspector_id=:i AND teacher=:t AND kind=:k""",
                i=checker["inspector_id"], t=row["teacher"], k=row["kind"])
            require(granted is not None, 403, "PERMISSION_DENIED")
            require(_subject_valid(conn, checker, row["teacher"]), 403,
                    "PERMISSION_DENIED")
            return {"submission_id": row["submission_id"],
                    "teacher": row["teacher"], "kind": row["kind"],
                    "version": int(row["version"]), "body": row["body"],
                    "content_fp": row["content_fp"],
                    "size": int(row["size"]),
                    "submitted_at": int(row["submitted_at"])}

    @app.get("/api/web/inspect/objects/{object_id}")
    def inspect_object(request: Request, object_id: str):
        with engine.begin() as conn:
            require_inspector(conn, request)
            raise HTTPException(403, "INSPECTOR_SCOPE")

    @app.get("/api/kind/admin/personal/{object_id}")
    def admin_personal(request: Request, object_id: str):
        identity._admin_id(engine, request)
        require(admin_can_read_personal(), 403, "ADMIN_NO_PERSONAL_ACCESS")

    @app.post("/api/web/ops/clear-local")
    def op_clear_local(request: Request, data: dict):
        require(type(data) is dict
                and set(data) == {"request_id", "scope"}
                and _valid_id(data.get("request_id"))
                and data.get("scope") == "local", 422, "INVALID_INPUT")
        with engine.begin() as conn:
            check(conn, request)
        # Clearing this computer is licensed only by the protected local
        # copy service on that device.  The garden service never grants
        # it, never acts on its behalf and records nothing.
        raise HTTPException(403, "LOCAL_CLEAR_NOT_SERVER_AUTHORIZED")

    @app.post("/api/web/ops/online-delete")
    def op_online_delete(request: Request, data: dict):
        require(type(data) is dict
                and set(data) == {"request_id", "scope", "profile_id",
                                  "confirm"}
                and _valid_id(data.get("request_id"))
                and data.get("scope") == "online"
                and _valid_id(data.get("profile_id")), 422, "INVALID_INPUT")
        with engine.begin() as conn:
            auth = check(conn, request)
            return record_online_delete(conn, auth, data["request_id"],
                                        data["profile_id"],
                                        data.get("confirm"))

    @app.get("/api/web/ops/{request_id}")
    def op_lookup(request: Request, request_id: str):
        with engine.begin() as conn:
            ident = check(conn, request)["identity"]
            require(_valid_id(request_id), 422, "INVALID_INPUT")
            row = one(conn, "SELECT * FROM kg_action_receipt "
                            "WHERE request_id=:r", r=request_id)
            require(row is not None, 404, "RECEIPT_NOT_FOUND")
            require(row["subject"] == ident["teacher"], 403,
                    "PERMISSION_DENIED")
            return _receipt_view(row, replayed=False)
