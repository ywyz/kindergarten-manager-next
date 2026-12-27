"""P3.2/P3.4 kindergarten identity service: registration, audit, class
selection, deactivation and trusted fixtures.  Additive to the frozen
P2.6 contract: the eight P2.6 routes and every legacy fixture path are
unchanged; accounts are gated here, stable teachers are never claimed
by display name, and a reserved preset teacher loses its credential.
"""
import secrets

from fastapi import HTTPException, Request, Response

from urllib.parse import urlsplit

from .db import one, run
from .security import digest, now, require, verifier


ALLOWED_REGISTER = ("site", "kindergarten", "account", "display_name", "password")
STATUSES = ("pending", "rejected", "approved", "active", "disabled")


def provision_admin(conn, admin_id, password, *, site, kindergarten):
    """Plain insert: a duplicate fixture id must fail loudly."""
    run(conn, "INSERT INTO kg_admin VALUES (:a,:s,:k,:v)",
        a=admin_id, s=site, k=kindergarten, v=verifier(password))


def provision_class(conn, class_id, name, *, site, kindergarten):
    """Plain insert: a duplicate fixture class must fail loudly."""
    run(conn, "INSERT INTO kg_class VALUES (:s,:k,:c,:n)",
        s=site, k=kindergarten, c=class_id, n=name)


def reserve_teacher(conn, teacher):
    """Reserve an existing preset stable teacher for audit association.

    The preset row keeps its identity but its old fixture credential is
    invalidated here: the reserved teacher can only ever be reached
    through an approved account.  A teacher that is already reserved,
    already claimed or still carrying a live session must not be
    reserved.
    """

    person = one(conn, "SELECT site, kindergarten, active FROM kg_person "
                       "WHERE teacher=:t FOR UPDATE", t=teacher)
    require(person, 404, "UNKNOWN_TEACHER")
    require(person["active"], 409, "TEACHER_INACTIVE")
    existing = one(conn, "SELECT teacher FROM kg_reserve WHERE teacher=:t",
                   t=teacher)
    require(existing is None, 409, "TEACHER_ALREADY_RESERVED")
    claimed = one(conn, "SELECT account FROM kg_account WHERE teacher=:t",
                  t=teacher)
    require(claimed is None, 409, "TEACHER_CLAIMED")
    live = one(conn, "SELECT COUNT(*) AS n FROM kg_session WHERE revoked=0 "
                     "AND slot IN (SELECT slot FROM kg_scope "
                     "WHERE teacher=:t)", t=teacher)
    require(int(live["n"]) == 0, 409, "TEACHER_HAS_SESSIONS")
    run(conn, "INSERT INTO kg_reserve VALUES (:t,:s,:k,:at)",
        t=teacher, s=person["site"], k=person["kindergarten"], at=now())
    run(conn, "UPDATE kg_person SET verifier=:v WHERE teacher=:t",
        v=verifier(secrets.token_urlsafe(32)), t=teacher)


def _check_garden(conn, site, kindergarten):
    preset = one(conn, "SELECT 1 AS ok FROM kg_class WHERE site=:s AND "
                       "kindergarten=:k LIMIT 1", s=site, k=kindergarten)
    if not preset:
        preset = one(conn, "SELECT 1 AS ok FROM kg_person WHERE site=:s "
                           "AND kindergarten=:k LIMIT 1", s=site,
                           k=kindergarten)
    return preset is not None


def register(conn, data):
    require(type(data) is dict, 422, "INVALID_INPUT")
    require(set(data) == set(ALLOWED_REGISTER), 422, "INVALID_INPUT")
    site, garden, account = (data.get(k) for k in
                             ("site", "kindergarten", "account"))
    display, password = data.get("display_name"), data.get("password")
    for value in (site, garden, account, display, password):
        require(type(value) is str and 0 < len(value) <= 64
                and value == value.strip(), 422, "INVALID_INPUT")
    require(type(password) is str and 8 <= len(password) <= 256,
            422, "INVALID_INPUT")
    require(_check_garden(conn, site, garden), 404, "UNKNOWN_GARDEN")
    clash = one(conn, "SELECT teacher FROM kg_person WHERE teacher=:a",
                a=account)
    require(clash is None, 409, "ACCOUNT_EXISTS")
    taken = one(conn, "SELECT account FROM kg_account WHERE account=:a",
                a=account)
    require(taken is None, 409, "ACCOUNT_EXISTS")
    run(conn, """INSERT INTO kg_account VALUES
        (:a,:id,:s,:k,:d,:v,'pending',NULL,NULL,NULL,:at)""",
        a=account, id=secrets.token_hex(16), s=site, k=garden, d=display,
        v=verifier(password), at=now())
    row = one(conn, "SELECT account_id FROM kg_account WHERE account=:a",
              a=account)
    return {"account_id": row["account_id"], "status": "pending"}


def _password_ok(stored, password):
    import hmac
    return bool(stored) and type(password) is str and len(password) <= 256 \
        and hmac.compare_digest(stored, verifier(password, stored[:32]))


def resolve_account(conn, teacher, password):
    """Gate an account login before the P2.6 device machinery runs.

    Returns the stable kg_person.teacher when the caller authenticated
    through a linked account; None when the name is a legacy preset
    teacher.  The credential is checked first so the status gates below
    never leak state without a correct password.
    """

    require(type(teacher) is str and 0 < len(teacher) <= 64,
            401, "INVALID_CREDENTIALS")
    row = one(conn, "SELECT * FROM kg_account WHERE account=:a FOR UPDATE",
              a=teacher)
    if row is None:
        return None
    require(_password_ok(row["verifier"], password),
            401, "INVALID_CREDENTIALS")
    if row["status"] == "disabled":
        raise HTTPException(403, "PERSON_DISABLED")
    if row["status"] in ("pending", "rejected"):
        raise HTTPException(403, "REVIEW_REQUIRED")
    if row["status"] == "approved":
        raise HTTPException(403, "CLASS_REQUIRED")
    if not row["teacher"]:
        raise HTTPException(403, "PROFILE_REQUIRED")
    member = one(conn, "SELECT class_id FROM kg_membership WHERE account=:a",
                 a=row["account"])
    require(member, 403, "CLASS_REQUIRED")
    return row["teacher"]


def require_not_reserved(conn, teacher):
    """A reserved preset teacher must go through its approved account."""

    reserved = one(conn, "SELECT teacher FROM kg_reserve WHERE teacher=:t",
                   t=teacher)
    require(not reserved, 403, "REVIEW_REQUIRED")


def member_lookup(conn):
    """The one trusted class source for binding and authenticate.

    A linked account resolves its class ONLY through its own kg_membership
    row.  Once that row is removed the identity has no class and must be
    refused immediately (403 CLASS_REQUIRED) — never fall back to the
    frozen preset class on kg_person.  Unlinked legacy preset teachers keep
    the original person-row class.
    """
    def class_of(teacher):
        row = one(conn, "SELECT class_id FROM kg_membership WHERE teacher=:t",
                  t=teacher)
        if row:
            return row["class_id"]
        linked = one(conn, "SELECT account FROM kg_account WHERE teacher=:t",
                     t=teacher)
        if linked:
            raise HTTPException(403, "CLASS_REQUIRED")
        return None
    return class_of


def me_status(conn, data):
    require(type(data) is dict, 422, "INVALID_INPUT")
    account, password = data.get("account"), data.get("password")
    require(type(account) is str and 0 < len(account) <= 64,
            401, "INVALID_CREDENTIALS")
    row = one(conn, "SELECT * FROM kg_account WHERE account=:a FOR UPDATE",
              a=account)
    require(row and _password_ok(row["verifier"], password),
            401, "INVALID_CREDENTIALS")
    member = one(conn, "SELECT class_id FROM kg_membership WHERE account=:a",
                 a=account)
    result = {"account_id": row["account_id"], "status": row["status"]}
    if row["teacher"]:
        result["teacher"] = row["teacher"]
    if member:
        result["class_id"] = member["class_id"]
    result["classes"] = _class_directory(conn, row)
    return result


def _class_directory(conn, row):
    if row["status"] not in ("approved", "active"):
        return []
    classes = run(conn, """SELECT class_id, name FROM kg_class
        WHERE site=:s AND kindergarten=:k ORDER BY class_id""",
        s=row["site"], k=row["kindergarten"]).mappings()
    return [dict(c) for c in classes]


def me_class(conn, data):
    require(type(data) is dict
            and set(data) == {"account", "password", "class_id"},
            422, "INVALID_INPUT")
    account, password, class_id = (data.get(k) for k in
                                   ("account", "password", "class_id"))
    require(type(account) is str and 0 < len(account) <= 64
            and type(class_id) is str and 0 < len(class_id) <= 64,
            422, "INVALID_INPUT")
    row = one(conn, "SELECT * FROM kg_account WHERE account=:a FOR UPDATE",
              a=account)
    require(row and _password_ok(row["verifier"], password),
            401, "INVALID_CREDENTIALS")
    member = one(conn,
                 "SELECT * FROM kg_membership WHERE account=:a FOR UPDATE",
                 a=account)
    if row["status"] == "active":
        require(member and member["class_id"] == class_id,
                409, "CLASS_CHANGED")
        return _selection(row, class_id)
    if row["status"] == "disabled":
        raise HTTPException(403, "PERSON_DISABLED")
    require(row["status"] == "approved", 403, "REVIEW_REQUIRED")
    garden = one(conn, """SELECT name FROM kg_class WHERE site=:s
        AND kindergarten=:k AND class_id=:c""",
        s=row["site"], k=row["kindergarten"], c=class_id)
    require(garden, 404, "UNKNOWN_CLASS")
    run(conn, "INSERT INTO kg_membership VALUES (:a,:t,:s,:k,:c,:at)",
        a=account, t=row["teacher"], s=row["site"],
        k=row["kindergarten"], c=class_id, at=now())
    run(conn, "UPDATE kg_account SET status='active' WHERE account=:a",
        a=account)
    _audit(conn, account, "select", detail=class_id)
    return _selection(row, class_id)


def _selection(row, class_id):
    result = {"status": "active", "class_id": class_id}
    if row["teacher"]:
        result["teacher"] = row["teacher"]
    return result


def admin_login(conn, data):
    require(type(data) is dict and set(data) <= {"admin_id", "password"}
            and type(data.get("admin_id")) is str
            and 0 < len(data["admin_id"]) <= 64,
            401, "INVALID_CREDENTIALS")
    row = one(conn, "SELECT * FROM kg_admin WHERE admin_id=:a FOR UPDATE",
              a=data["admin_id"])
    require(row and _password_ok(row["verifier"], data.get("password")),
            401, "INVALID_CREDENTIALS")
    token = secrets.token_urlsafe(32)
    run(conn, "INSERT INTO kg_admin_session VALUES (:h,:a,:e,0)",
        h=digest(token), a=row["admin_id"], e=now() + 8 * 3600000)
    return token, row


def require_admin(conn, request, site, kindergarten):
    token = request.cookies.get("kg_admin", "")
    require(token, 401, "ADMIN_REQUIRED")
    row = one(conn, """SELECT s.*, a.site, a.kindergarten
        FROM kg_admin_session s JOIN kg_admin a ON a.admin_id=s.admin_id
        WHERE s.token_hash=:h""", h=digest(token))
    require(row and not row["revoked"] and row["expires_at"] > now(),
            401, "ADMIN_REQUIRED")
    require(row["site"] == site and row["kindergarten"] == kindergarten,
            403, "ADMIN_SCOPE")
    return row


def _audit(conn, subject, action, admin=None, detail=None):
    run(conn, "INSERT INTO kg_audit(subject,action,admin,at,detail) "
        "VALUES (:s,:a,:m,:t,:d)",
        s=subject, a=action, m=admin, t=now(), d=detail)


def audit_registration(conn, account_id, decision, teacher, admin,
                       mappings=None):
    row = one(conn, "SELECT * FROM kg_account WHERE account_id=:i FOR UPDATE",
              i=account_id)
    require(row, 404, "UNKNOWN_ACCOUNT")
    require_admin(conn, admin["request"], row["site"],
                  row["kindergarten"])
    require(decision in ("approve", "reject", "reopen"),
            422, "INVALID_INPUT")
    if decision != "approve":
        require(teacher is None, 422, "INVALID_INPUT")
    status = row["status"]
    if decision == "approve":
        require(status == "pending", 409, "STATE_CONFLICT")
        _check_mapping(row, teacher, mappings)
        new_status = "approved"
        _claim_teacher(conn, row, teacher)
    elif decision == "reject":
        require(status == "pending", 409, "STATE_CONFLICT")
        new_status = "rejected"
    else:
        require(status == "rejected", 409, "STATE_CONFLICT")
        new_status = "pending"
    run(conn, "UPDATE kg_account SET status=:st, audit_at=:at, "
        "audit_admin=:ad WHERE account=:a",
        st=new_status, at=now(), ad=admin["admin_id"], a=row["account"])
    _audit(conn, row["account"], decision, admin["admin_id"],
           detail=new_status)
    return {"status": new_status}


def _check_mapping(row, teacher, mappings):
    """A protected audit must match the trusted manifest mapping exactly:
    a mapped account can only ever be approved for its mapped stable
    teacher, and a mapped teacher can only be claimed by its mapped
    account.  Unmapped preset identities keep the frozen flow."""
    if not mappings:
        return
    for entry in mappings:
        by_account = entry["account"] == row["account"]
        by_teacher = teacher is not None and entry["teacher"] == teacher
        if by_account or by_teacher:
            require(by_account and by_teacher
                    and entry["site"] == row["site"]
                    and entry["kindergarten"] == row["kindergarten"],
                    409, "GARDEN_MAPPING_MISMATCH")


def _claim_teacher(conn, row, teacher):
    if teacher is None:
        return
    require(type(teacher) is str and 0 < len(teacher) <= 64,
            422, "INVALID_INPUT")
    require(row["teacher"] is None, 409, "TEACHER_CLAIMED")
    person = one(conn, "SELECT site, kindergarten, active FROM kg_person "
                       "WHERE teacher=:t FOR UPDATE", t=teacher)
    require(person, 404, "UNKNOWN_TEACHER")
    require(person["active"], 409, "TEACHER_INACTIVE")
    require(person["site"] == row["site"]
            and person["kindergarten"] == row["kindergarten"],
            403, "ADMIN_SCOPE")
    reserved = one(conn, "SELECT teacher FROM kg_reserve WHERE teacher=:t",
                   t=teacher)
    require(reserved, 409, "TEACHER_NOT_RESERVED")
    claim = one(conn, "SELECT account FROM kg_account WHERE teacher=:t",
                t=teacher)
    require(claim is None, 409, "TEACHER_CLAIMED")
    run(conn, "UPDATE kg_account SET teacher=:t WHERE account=:a",
        t=teacher, a=row["account"])
    run(conn, "UPDATE kg_person SET verifier=:v WHERE teacher=:t",
        v=row["verifier"], t=teacher)


def deactivate(conn, account_id, admin):
    row = one(conn, "SELECT * FROM kg_account WHERE account_id=:i FOR UPDATE",
              i=account_id)
    require(row, 404, "UNKNOWN_ACCOUNT")
    require_admin(conn, admin["request"], row["site"],
                  row["kindergarten"])
    require(row["status"] != "disabled", 409, "STATE_CONFLICT")
    # Lock order matches login: the account row first, then the stable
    # person row.  A concurrent login either sees the disabled status or
    # has committed before this transaction, and its fresh session is
    # revoked here because the slot scan runs after the person lock.
    # Devices are never touched: they belong to the station, not to one
    # account, so another teacher can still sign in on the same device.
    revoked = 0
    if row["teacher"]:
        person = one(conn, "SELECT teacher FROM kg_person WHERE teacher=:t "
                           "FOR UPDATE", t=row["teacher"])
        require(person, 404, "UNKNOWN_TEACHER")
        result = run(conn, "UPDATE kg_session SET revoked=1 WHERE revoked=0 "
                           "AND slot IN (SELECT slot FROM kg_scope "
                           "WHERE teacher=:t)", t=row["teacher"])
        revoked = int(result.rowcount or 0)
    run(conn, "UPDATE kg_account SET status='disabled', audit_at=:at, "
        "audit_admin=:ad WHERE account=:a",
        at=now(), ad=admin["admin_id"], a=row["account"])
    _audit(conn, row["account"], "deactivate", admin["admin_id"],
           detail="sessions:%d" % revoked)
    return {"status": "disabled", "revoked_sessions": revoked}


def attach_account(result, conn):
    """Attach the login name of the linked, active account.

    The stable teacher in identity is authoritative: the account is found
    by that teacher, never by display name.  Unlinked preset identities
    pass through unchanged.  A linked account that is no longer active
    must not keep acting, so its session is refused here.
    """

    identity = result.get("identity") or {}
    teacher = identity.get("teacher")
    if not teacher:
        return result
    row = one(conn, "SELECT account, status FROM kg_account WHERE teacher=:t",
              t=teacher)
    if row is None:
        return result
    require(row["status"] == "active", 403, "PERSON_DISABLED")
    result["account"] = row["account"]
    return result


def _admin_id(engine, request):
    token = request.cookies.get("kg_admin", "")
    require(token, 401, "ADMIN_REQUIRED")
    with engine.connect() as conn:
        row = one(conn, "SELECT admin_id FROM kg_admin_session "
                        "WHERE token_hash=:h AND revoked=0 AND expires_at>:t",
                  h=digest(token), t=now())
    require(row, 401, "ADMIN_REQUIRED")
    return row["admin_id"]


def register_routes(app, engine, origin, ttl_ms, mappings=None):
    cookie = dict(secure=urlsplit(origin).scheme == "https",
                  httponly=True, samesite="strict", path="/api/kind")

    @app.post("/api/web/register", status_code=201)
    def do_register(data: dict):
        with engine.begin() as conn:
            return register(conn, data)

    @app.post("/api/web/me/status")
    def do_status(data: dict):
        with engine.begin() as conn:
            return me_status(conn, data)

    @app.post("/api/web/me/class")
    def do_class(data: dict):
        with engine.begin() as conn:
            return me_class(conn, data)

    @app.post("/api/kind/login")
    def admin_sign_in(response: Response, data: dict):
        with engine.begin() as conn:
            token, _ = admin_login(conn, data)
        response.set_cookie("kg_admin", token, **cookie)
        return {"authenticated": True, "boundary": "kindergarten-admin"}

    @app.post("/api/kind/admin/registrations/{account_id}")
    def audit_route(account_id: str, request: Request, data: dict):
        require(type(data) is dict, 422, "INVALID_INPUT")
        admin = {"request": request,
                 "admin_id": _admin_id(engine, request)}
        with engine.begin() as conn:
            return audit_registration(
                conn, account_id, data.get("decision"),
                data.get("teacher"), admin, mappings=mappings)

    @app.post("/api/kind/admin/accounts/{account_id}/deactivate")
    def deactivate_route(account_id: str, request: Request, data: dict):
        require(type(data) is dict, 422, "INVALID_INPUT")
        admin = {"request": request,
                 "admin_id": _admin_id(engine, request)}
        with engine.begin() as conn:
            return deactivate(conn, account_id, admin)

    @app.post("/api/kind/logout")
    def admin_logout(request: Request):
        token = request.cookies.get("kg_admin", "")
        with engine.begin() as conn:
            if token:
                run(conn, "UPDATE kg_admin_session SET revoked=1 "
                    "WHERE token_hash=:h", h=digest(token))
        return {"revoked": True}
