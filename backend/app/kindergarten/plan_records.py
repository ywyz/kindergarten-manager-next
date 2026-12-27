"""P3d-01 personal online daily records (isolated synthetic verification).

Enabled only by ``create_app(isolated=True, personal_enabled=True)`` and
only for a synthetic kg_person already preset by ``provision_personal``.
The original work_day plan keeps kg_version and kg_person.head as its one
authority: the new route and the old daily-plans/versions save both keep the
same compatibility rows plus the change stream and op receipts in one
transaction.  Every other date uses the additive 0004 tables.  All versions
are append only.  No HTTP delete exists: only the trusted fixture
``mark_deleted`` writes a synthetic delete marker, and only on a new date.
"""

import base64
import hashlib
import hmac
import re
import secrets
from datetime import date as _calendar_date

from fastapi import HTTPException, Request

from . import identity
from .db import one, run
from .security import authenticate, digest, now, require

SCHEMA = 1
OP_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
PLAN_PATTERN = re.compile(r"[0-9a-f]{32}")
BODY_MAX = 100000
JS_MAX = 2 ** 53 - 1
EMPTY_FP = hashlib.sha256(b"").hexdigest()
KIND_UPSERT = "upsert"
KIND_DELETE = "delete"
CURSOR_SALT = "p3d-01-change-cursor"
PAYLOAD_KEYS = frozenset((
    "schema", "identity", "key_version", "date", "plan_id", "baseline",
    "op_no", "body", "content_fp",
))


def _valid_int(value, minimum=0, maximum=JS_MAX):
    return type(value) is int and minimum <= value <= maximum


def _valid_op(value):
    return type(value) is str and bool(OP_PATTERN.fullmatch(value))


def _valid_plan(value):
    return type(value) is str and bool(PLAN_PATTERN.fullmatch(value))


def _valid_date(value):
    if type(value) is not str or len(value) != 10:
        return False
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        _calendar_date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _strict_identity(left, right):
    """Dict equality that never equates a bool with an int."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return (set(left) == set(right)
                and all(_strict_identity(left[k], right[k]) for k in left))
    if isinstance(left, (list, tuple)):
        return (len(left) == len(right)
                and all(_strict_identity(a, b)
                        for a, b in zip(left, right)))
    return left == right


def _receipt(plan_id, plan_date, version, baseline, op_no, content_fp,
             position, kind):
    return {
        "schema": SCHEMA, "status": "matched", "date": plan_date,
        "plan_id": plan_id, "version": int(version),
        "result_version": int(version), "baseline": int(baseline),
        "op_no": op_no, "content_fp": content_fp,
        "position": int(position), "kind": kind,
    }


def _ready(conn, auth):
    """Gate every personal read/write and the compatibility write.

    Confirms the teacher is preset (epoch row) and that the preset work_day
    plan still matches this live authorization fact-for-fact: plan_id,
    site, kindergarten, teacher, profile_id, class_id, editor_generation,
    work_day date, mirrored head and the head version's digest.  Missing or
    mismatched facts refuse without leaking or writing anything.
    """
    ident = auth["identity"]
    epoch_row = one(conn, "SELECT * FROM kg_personal_epoch WHERE teacher=:t",
                    t=ident["teacher"])
    if epoch_row is None:
        raise HTTPException(409, "PERSONAL_NOT_READY")
    plan_id = auth.get("plan_id")
    head = auth.get("head")
    plan = one(conn, "SELECT * FROM kg_personal_plan WHERE plan_id=:p "
                     "AND teacher=:t AND is_work_day=1",
               p=plan_id, t=ident["teacher"])
    if (plan is None or type(head) is not int
            or plan["plan_id"] != plan_id
            or plan["plan_date"] != ident["date"]
            or not _plan_in_scope(plan, ident)
            or int(plan["head"]) != head):
        raise HTTPException(403, "PERSONAL_SCOPE_MISMATCH")
    head_row = one(conn, "SELECT version, content_fp, body FROM kg_version "
                         "WHERE plan_id=:p AND version=:v",
                   p=plan["plan_id"], v=head)
    if head_row is None or digest(head_row["body"]) != head_row["content_fp"]:
        raise HTTPException(409, "PERSONAL_DATA_INVALID")
    return {"epoch": epoch_row["epoch"], "key_hex": epoch_row["hmac_key"],
            "plan": plan, "head": head_row}


def personal_ready(conn, auth):
    """Truthful login/session flag helper: True only when _ready passes."""
    try:
        _ready(conn, auth)
    except HTTPException:
        return False
    return True


def _record_change(conn, *, plan_id, teacher, plan_date, version, baseline,
                   op_no, content_fp, size, kind):
    """Append one change event in the current transaction.  Test can
    monkeypatch this single hook to prove atomic rollback."""

    result = run(conn, """INSERT INTO kg_personal_change
        (plan_id, teacher, plan_date, version, baseline, op_no, content_fp,
         size, kind, created_at)
        VALUES (:p,:t,:d,:v,:b,:o,:f,:sz,:k,:at)""",
        p=plan_id, t=teacher, d=plan_date, v=version, b=baseline, o=op_no,
        f=content_fp, sz=size, k=kind, at=now())
    position = result.lastrowid
    require(type(position) is int and 0 < position <= JS_MAX,
            500, "CHANGE_POSITION_INVALID")
    return int(position)


def _insert_op(conn, *, teacher, op_no, plan_id, plan_date, kind, origin,
               baseline, result_version, content_fp, position):
    run(conn, """INSERT INTO kg_personal_op
        (teacher, op_no, plan_id, plan_date, kind, origin, baseline,
         result_version, content_fp, position, created_at)
        VALUES (:t,:o,:p,:d,:k,:og,:b,:v,:f,:pos,:at)""",
        t=teacher, o=op_no, p=plan_id, d=plan_date, k=kind, og=origin,
        b=baseline, v=result_version, f=content_fp, pos=position, at=now())


def _scope_tuple(ident):
    return (ident["site"], ident["kindergarten"], ident["teacher"],
            ident["profile_id"], ident["class_id"], ident["editor_generation"])


def _plan_in_scope(plan, ident):
    return (plan["teacher"] == ident["teacher"]
            and plan["site"] == ident["site"]
            and plan["kindergarten"] == ident["kindergarten"]
            and plan["profile_id"] == ident["profile_id"]
            and plan["class_id"] == ident["class_id"]
            and int(plan["editor_generation"]) == int(ident["editor_generation"]))


def _validate_save(data, auth):
    require(type(data) is dict and set(data) == PAYLOAD_KEYS,
            422, "INVALID_INPUT")
    require(type(data["schema"]) is int and data["schema"] == SCHEMA,
            422, "INVALID_INPUT")
    require(type(data["identity"]) is dict, 422, "INVALID_INPUT")
    require(_strict_identity(data["identity"], auth["identity"]),
            403, "PERMISSION_DENIED")
    require(type(data["key_version"]) is int, 422, "INVALID_INPUT")
    require(data["key_version"] == auth["key_version"], 409, "GRANT_CHANGED")
    require(_valid_date(data["date"]), 422, "INVALID_INPUT")
    op_no = data["op_no"]
    require(_valid_op(op_no), 422, "INVALID_INPUT")
    base = data["baseline"]
    require(_valid_int(base, 0, JS_MAX - 1), 422, "INVALID_INPUT")
    plan_id = data["plan_id"]
    if base == 0:
        require(plan_id is None, 422, "INVALID_INPUT")
    else:
        require(_valid_plan(plan_id), 422, "INVALID_INPUT")
    body = data["body"]
    require(type(body) is str and 0 < len(body) <= BODY_MAX,
            422, "INVALID_INPUT")
    fp = digest(body)
    require(type(data["content_fp"]) is str and data["content_fp"] == fp,
            422, "INVALID_CONTENT")
    return plan_id, base, op_no, body, fp


def _op_receipt(op):
    return _receipt(op["plan_id"], op["plan_date"], op["result_version"],
                    op["baseline"], op["op_no"], op["content_fp"],
                    op["position"], op["kind"])


def save_personal(conn, auth, data):
    ident = auth["identity"]
    plan_id, base, op_no, body, fp = _validate_save(data, auth)
    plan_date = data["date"]
    _ready(conn, auth)
    op = one(conn, """SELECT * FROM kg_personal_op
        WHERE teacher=:t AND op_no=:o FOR UPDATE""",
        t=ident["teacher"], o=op_no)
    if op is not None:
        replay_plan = one(conn, "SELECT * FROM kg_personal_plan "
                                "WHERE plan_id=:p", p=op["plan_id"])
        require(replay_plan is not None and _plan_in_scope(replay_plan, ident),
                403, "PERMISSION_DENIED")
        expected_origin = ("personal_create" if base == 0
                           else "personal_update")
        same_object = (plan_id is None and base == 0) or (
            plan_id == op["plan_id"])
        require(op["origin"] == expected_origin
                and op["plan_date"] == plan_date
                and op["kind"] == KIND_UPSERT
                and int(op["baseline"]) == base
                and op["content_fp"] == fp and same_object,
                409, "OP_CONFLICT")
        return _op_receipt(op)
    legacy = one(conn, "SELECT 1 AS hit FROM kg_version "
                       "WHERE plan_id=:p AND op_no=:o",
                 p=auth["plan_id"], o=op_no)
    require(legacy is None, 409, "OP_CONFLICT")
    if base == 0:
        return _create_personal(conn, auth, ident, plan_date, op_no, body, fp)
    return _append_personal(conn, auth, ident, plan_id, plan_date, base,
                            op_no, body, fp)


def _create_personal(conn, auth, ident, plan_date, op_no, body, fp):
    require(plan_date != ident["date"], 409, "VERSION_CONFLICT")
    scope = _scope_tuple(ident)
    existing = one(conn, """SELECT plan_id FROM kg_personal_plan
        WHERE site=:s AND kindergarten=:k AND teacher=:t AND profile_id=:pi
          AND class_id=:c AND editor_generation=:e AND plan_date=:d
        FOR UPDATE""",
        s=scope[0], k=scope[1], t=scope[2], pi=scope[3], c=scope[4],
        e=scope[5], d=plan_date)
    require(existing is None, 409, "VERSION_CONFLICT")
    new_id = secrets.token_hex(16)
    created = now()
    run(conn, """INSERT INTO kg_personal_plan
        (plan_id, teacher, site, kindergarten, profile_id, class_id,
         editor_generation, plan_date, head, deleted, is_work_day, created_at)
        VALUES (:p,:t,:s,:k,:pi,:c,:e,:d,0,0,0,:at)""",
        p=new_id, t=scope[2], s=scope[0], k=scope[1], pi=scope[3],
        c=scope[4], e=scope[5], d=plan_date, at=created)
    size = len(body.encode("utf-8"))
    run(conn, """INSERT INTO kg_personal_version
        (plan_id, version, baseline, op_no, content_fp, size, body, deleted,
         created_at)
        VALUES (:p,1,0,:o,:f,:sz,:b,0,:at)""",
        p=new_id, o=op_no, f=fp, sz=size, b=body, at=created)
    run(conn, "UPDATE kg_personal_plan SET head=1 WHERE plan_id=:p",
        p=new_id)
    position = _record_change(conn, plan_id=new_id, teacher=scope[2],
                              plan_date=plan_date, version=1, baseline=0,
                              op_no=op_no, content_fp=fp, size=size,
                              kind=KIND_UPSERT)
    _insert_op(conn, teacher=scope[2], op_no=op_no, plan_id=new_id,
               plan_date=plan_date, kind=KIND_UPSERT, origin="personal_create",
               baseline=0, result_version=1, content_fp=fp,
               position=position)
    return _receipt(new_id, plan_date, 1, 0, op_no, fp, position, KIND_UPSERT)


def _append_personal(conn, auth, ident, plan_id, plan_date, base, op_no,
                     body, fp):
    plan = one(conn, "SELECT * FROM kg_personal_plan WHERE plan_id=:p "
                    "FOR UPDATE", p=plan_id)
    require(plan is not None, 404, "PLAN_NOT_FOUND")
    require(_plan_in_scope(plan, ident), 403, "PERMISSION_DENIED")
    require(plan["plan_date"] == plan_date, 409, "VERSION_CONFLICT")
    require(not plan["deleted"], 409, "VERSION_CONFLICT")
    require(int(plan["head"]) == base, 409, "VERSION_CONFLICT")
    version = base + 1
    size = len(body.encode("utf-8"))
    created = now()
    if plan["is_work_day"]:
        require(plan_id == auth["plan_id"], 409, "VERSION_CONFLICT")
        require(int(auth["head"]) == base, 409, "VERSION_CONFLICT")
        run(conn, """INSERT INTO kg_version
            (plan_id, version, baseline, op_no, content_fp, body)
            VALUES (:p,:v,:b,:o,:f,:body)""",
            p=plan_id, v=version, b=base, o=op_no, f=fp, body=body)
        run(conn, "UPDATE kg_person SET head=:v WHERE plan_id=:p",
            v=version, p=plan_id)
    else:
        run(conn, """INSERT INTO kg_personal_version
            (plan_id, version, baseline, op_no, content_fp, size, body,
             deleted, created_at)
            VALUES (:p,:v,:b,:o,:f,:sz,:body,0,:at)""",
            p=plan_id, v=version, b=base, o=op_no, f=fp, sz=size, body=body,
            at=created)
    run(conn, "UPDATE kg_personal_plan SET head=:v WHERE plan_id=:p",
        v=version, p=plan_id)
    position = _record_change(conn, plan_id=plan_id, teacher=ident["teacher"],
                              plan_date=plan_date, version=version,
                              baseline=base, op_no=op_no, content_fp=fp,
                              size=size, kind=KIND_UPSERT)
    _insert_op(conn, teacher=ident["teacher"], op_no=op_no, plan_id=plan_id,
               plan_date=plan_date, kind=KIND_UPSERT, origin="personal_update",
               baseline=base, result_version=version, content_fp=fp,
               position=position)
    return _receipt(plan_id, plan_date, version, base, op_no, fp, position,
                    KIND_UPSERT)


def get_personal_operation(conn, auth, op_no):
    ident = auth["identity"]
    _ready(conn, auth)
    require(_valid_op(op_no), 422, "INVALID_INPUT")
    row = one(conn, "SELECT * FROM kg_personal_op "
                    "WHERE teacher=:t AND op_no=:o",
              t=ident["teacher"], o=op_no)
    if row is None:
        return {"schema": SCHEMA, "status": "unknown"}
    plan = one(conn, "SELECT * FROM kg_personal_plan WHERE plan_id=:p",
               p=row["plan_id"])
    require(plan is not None and _plan_in_scope(plan, ident),
            403, "PERMISSION_DENIED")
    _version_facts(conn, plan, int(row["result_version"]), row["kind"],
                   row["content_fp"])
    return _op_receipt(row)


def _load_version(conn, plan, version):
    if plan["is_work_day"]:
        return one(conn, "SELECT body, content_fp, 0 AS deleted FROM "
                         "kg_version WHERE plan_id=:p AND version=:v",
                   p=plan["plan_id"], v=version)
    return one(conn, "SELECT body, content_fp, deleted FROM "
                     "kg_personal_version WHERE plan_id=:p AND version=:v",
               p=plan["plan_id"], v=version)


def _version_facts(conn, plan, version, kind, content_fp):
    """Refuse missing or corrupted history; never answer with empty body."""
    row = _load_version(conn, plan, version)
    if row is None:
        raise HTTPException(409, "PERSONAL_DATA_INVALID")
    if kind == KIND_UPSERT:
        if digest(row["body"]) != content_fp or row["content_fp"] != content_fp:
            raise HTTPException(409, "PERSONAL_DATA_INVALID")
    else:
        if (kind != KIND_DELETE or content_fp != EMPTY_FP
                or int(row["deleted"]) != 1):
            raise HTTPException(409, "PERSONAL_DATA_INVALID")
    return row


def _version_body(conn, plan, version, content_fp):
    return _version_facts(conn, plan, int(version), KIND_UPSERT,
                          content_fp)["body"]


def get_personal_version(conn, auth, plan_id, version):
    ident = auth["identity"]
    _ready(conn, auth)
    require(_valid_plan(plan_id), 422, "INVALID_INPUT")
    require(_valid_int(version, 1), 422, "INVALID_INPUT")
    plan = one(conn, "SELECT * FROM kg_personal_plan WHERE plan_id=:p",
               p=plan_id)
    require(plan is not None, 404, "PLAN_NOT_FOUND")
    require(_plan_in_scope(plan, ident), 403, "PERMISSION_DENIED")
    change = one(conn, """SELECT * FROM kg_personal_change
        WHERE plan_id=:p AND version=:v""", p=plan_id, v=version)
    require(change is not None, 404, "VERSION_NOT_FOUND")
    row = _version_facts(conn, plan, int(change["version"]),
                         change["kind"], change["content_fp"])
    receipt = _receipt(change["plan_id"], change["plan_date"],
                       change["version"], change["baseline"], change["op_no"],
                       change["content_fp"], change["position"],
                       change["kind"])
    if change["kind"] == KIND_UPSERT:
        receipt["body"] = row["body"]
    return receipt


CURSOR_VERSION = "v1"


def _cursor_tag(ident, epoch, position, key_hex):
    message = "|".join(str(part) for part in (
        CURSOR_SALT, ident["site"], ident["kindergarten"],
        ident["teacher"], ident["profile_id"], ident["class_id"],
        int(ident["editor_generation"]), epoch, int(position)))
    return hmac.new(bytes.fromhex(key_hex), message.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _encode_cursor(ident, epoch, position, key_hex):
    tag = _cursor_tag(ident, epoch, position, key_hex)
    raw = "%s:%s:%d:%s" % (CURSOR_VERSION, epoch, int(position), tag)
    return base64.urlsafe_b64encode(raw.encode("ascii")).decode(
        "ascii").rstrip("=")


def _decode_cursor(ident, epoch, cursor, key_hex):
    bad = HTTPException(410, "CURSOR_EXPIRED")
    if type(cursor) is not str or not cursor or len(cursor) > 512:
        raise bad
    if re.fullmatch(r"[A-Za-z0-9_-]+", cursor) is None:
        raise bad
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        canonical = base64.urlsafe_b64encode(raw_bytes).decode(
            "ascii").rstrip("=")
        if canonical != cursor:
            raise ValueError("non-canonical cursor")
        parts = raw_bytes.decode("ascii").split(":")
        if len(parts) != 4 or parts[0] != CURSOR_VERSION:
            raise ValueError("bad cursor")
        epoch_part, position_part, tag = parts[1], parts[2], parts[3]
        if re.fullmatch(r"[0-9a-f]{32}", epoch_part) is None:
            raise ValueError("bad cursor")
        if re.fullmatch(r"0|[1-9][0-9]*", position_part) is None:
            raise ValueError("bad cursor")
        position = int(position_part)
        if not _valid_int(position):
            raise ValueError("bad cursor")
        if re.fullmatch(r"[0-9a-f]{64}", tag) is None:
            raise ValueError("bad cursor")
    except Exception:
        raise bad
    if epoch_part != epoch:
        raise bad
    expected = _cursor_tag(ident, epoch, position, key_hex)
    if not hmac.compare_digest(tag, expected):
        raise bad
    return position


def get_changes(conn, auth, cursor=None, limit=20):
    ident = auth["identity"]
    ready = _ready(conn, auth)
    epoch = ready["epoch"]
    key_hex = ready["key_hex"]
    require(_valid_int(limit, 1, 50), 422, "INVALID_INPUT")
    scope = {"t": ident["teacher"], "s": ident["site"],
             "k": ident["kindergarten"], "pi": ident["profile_id"],
             "cls": ident["class_id"],
             "eg": int(ident["editor_generation"])}
    in_scope = ("p.teacher=:t AND p.site=:s AND p.kindergarten=:k "
                "AND p.profile_id=:pi AND p.class_id=:cls "
                "AND p.editor_generation=:eg")
    if cursor is None:
        position = 0
    else:
        position = _decode_cursor(ident, epoch, cursor, key_hex)
        if position != 0:
            exists = one(conn, "SELECT 1 AS ok FROM kg_personal_change c "
                               "JOIN kg_personal_plan p ON p.plan_id=c.plan_id "
                               "WHERE c.teacher=:t AND c.position=:p AND "
                               + in_scope, p=position, **scope)
            if exists is None:
                raise HTTPException(410, "CURSOR_EXPIRED")
    rows = run(conn, "SELECT c.* FROM kg_personal_change c "
                     "JOIN kg_personal_plan p ON p.plan_id=c.plan_id "
                     "WHERE c.teacher=:t AND c.position>:p AND " + in_scope
                     + " ORDER BY c.position ASC LIMIT :lim",
               p=position, lim=limit + 1, **scope).mappings().all()
    has_more = len(rows) > limit
    page = rows[:limit]

    items = []
    for row in page:
        plan = one(conn, "SELECT * FROM kg_personal_plan WHERE plan_id=:p",
                   p=row["plan_id"])
        require(plan is not None and _plan_in_scope(plan, ident),
                403, "PERMISSION_DENIED")
        facts = _version_facts(conn, plan, int(row["version"]), row["kind"],
                               row["content_fp"])
        item = _receipt(row["plan_id"], row["plan_date"], row["version"],
                        row["baseline"], row["op_no"], row["content_fp"],
                        row["position"], row["kind"])
        if row["kind"] == KIND_UPSERT:
            item["body"] = facts["body"]
        items.append(item)
    next_position = int(page[-1]["position"]) if page else position
    return {
        "schema": SCHEMA,
        "epoch": epoch,
        "items": items,
        "next_cursor": _encode_cursor(ident, epoch, next_position, key_hex),
        "has_more": has_more,
    }


def legacy_precheck(conn, auth):
    """The compatibility write requires the same preset and live scope."""
    _ready(conn, auth)


def legacy_op_guard(conn, auth, *, op, baseline, content_fp):
    """Old daily-plans/versions must not reuse a personal op number for a
    different object, date, baseline, origin or content."""

    ident = auth["identity"]
    row = one(conn, "SELECT * FROM kg_personal_op "
                    "WHERE teacher=:t AND op_no=:o",
              t=ident["teacher"], o=op)
    if row is None:
        return
    require(row["plan_id"] == auth["plan_id"]
            and row["plan_date"] == ident["date"]
            and row["kind"] == KIND_UPSERT
            and row["origin"] in ("legacy_seed", "legacy_save",
                                  "personal_update")
            and int(row["baseline"]) == baseline
            and row["content_fp"] == content_fp,
            409, "OP_CONFLICT")


def legacy_save_recorded(conn, auth, *, op, baseline, content_fp, body):
    """After the old save advanced kg_version and kg_person.head, mirror the
    work_day plan head and append the change event and receipt in the same
    transaction.  An unprovisioned teacher keeps the frozen old contract."""

    ident = auth["identity"]
    plan = one(conn, "SELECT * FROM kg_personal_plan "
                     "WHERE plan_id=:p AND is_work_day=1 FOR UPDATE",
               p=auth["plan_id"])
    if plan is None:
        return None
    require(_plan_in_scope(plan, ident), 403, "PERMISSION_DENIED")
    require(int(plan["head"]) == baseline and not plan["deleted"],
            409, "VERSION_CONFLICT")
    version = baseline + 1
    run(conn, "UPDATE kg_personal_plan SET head=:v WHERE plan_id=:p",
        v=version, p=auth["plan_id"])
    position = _record_change(conn, plan_id=auth["plan_id"],
                              teacher=ident["teacher"],
                              plan_date=plan["plan_date"], version=version,
                              baseline=baseline, op_no=op,
                              content_fp=content_fp,
                              size=len(body.encode("utf-8")),
                              kind=KIND_UPSERT)
    _insert_op(conn, teacher=ident["teacher"], op_no=op,
               plan_id=auth["plan_id"], plan_date=plan["plan_date"],
               kind=KIND_UPSERT, origin="legacy_save", baseline=baseline,
               result_version=version, content_fp=content_fp,
               position=position)
    return position


def provision_personal(conn, *, teacher):
    """Trusted fixture: preset the original work_day plan once per teacher.

    Registers the existing kg_person.plan_id / head / work_day and every
    kg_version row (including old op numbers) as the work_day personal plan,
    generating change events and op receipts plus the initial epoch.  No
    HTTP route calls this."""

    require(type(teacher) is str and 0 < len(teacher) <= 64, 422, "INVALID_INPUT")
    person = one(conn, "SELECT * FROM kg_person WHERE teacher=:t FOR UPDATE",
                 t=teacher)
    require(person is not None, 404, "UNKNOWN_TEACHER")
    existing = one(conn, "SELECT 1 AS ok FROM kg_personal_plan "
                         "WHERE teacher=:t AND is_work_day=1", t=teacher)
    require(existing is None, 409, "PERSONAL_ALREADY_PROVISIONED")
    taken = one(conn, "SELECT 1 AS ok FROM kg_personal_epoch WHERE teacher=:t",
                t=teacher)
    require(taken is None, 409, "PERSONAL_ALREADY_PROVISIONED")
    plan_id = person["plan_id"]
    created = now()
    run(conn, """INSERT INTO kg_personal_plan
        (plan_id, teacher, site, kindergarten, profile_id, class_id,
         editor_generation, plan_date, head, deleted, is_work_day, created_at)
        VALUES (:p,:t,:s,:k,:pi,:c,:e,:d,:h,0,1,:at)""",
        p=plan_id, t=teacher, s=person["site"], k=person["kindergarten"],
        pi=person["profile_id"], c=person["class_id"],
        e=person["editor_generation"], d=person["work_day"],
        h=int(person["head"]), at=created)
    versions = run(conn, """SELECT plan_id, version, baseline, op_no,
        content_fp, body FROM kg_version WHERE plan_id=:p
        ORDER BY version ASC""", p=plan_id).mappings().all()
    require(len(versions) > 0
            and int(versions[-1]["version"]) == int(person["head"]),
            409, "VERSION_CONFLICT")
    for row in versions:
        body = row["body"]
        fp = digest(body)
        size = len(body.encode("utf-8"))
        position = _record_change(conn, plan_id=plan_id, teacher=teacher,
                                  plan_date=person["work_day"],
                                  version=int(row["version"]),
                                  baseline=int(row["baseline"]),
                                  op_no=row["op_no"], content_fp=fp,
                                  size=size, kind=KIND_UPSERT)
        _insert_op(conn, teacher=teacher, op_no=row["op_no"],
                   plan_id=plan_id, plan_date=person["work_day"],
                   kind=KIND_UPSERT, origin="legacy_seed",
                   baseline=int(row["baseline"]),
                   result_version=int(row["version"]), content_fp=fp,
                   position=position)
    epoch = secrets.token_hex(16)
    key_hex = secrets.token_hex(32)
    run(conn, "INSERT INTO kg_personal_epoch VALUES (:t,:e,:k,:at)",
        t=teacher, e=epoch, k=key_hex, at=created)
    return {"schema": SCHEMA, "teacher": teacher, "plan_id": plan_id,
            "epoch": epoch, "versions": len(versions)}


def mark_deleted(conn, *, teacher, plan_id, baseline, op_no):
    """Trusted fixture only: write a synthetic delete marker on a new-date
    plan.  Locks the teacher row first, then the op slot and the plan in the
    same order the save path takes.  The old work_day plan is protected and
    never marked.  No HTTP delete route exists and no real deletion happens."""

    require(type(teacher) is str and 0 < len(teacher) <= 64,
            422, "INVALID_INPUT")
    require(_valid_plan(plan_id), 422, "INVALID_INPUT")
    require(_valid_int(baseline, 1, JS_MAX - 1), 422, "INVALID_INPUT")
    require(_valid_op(op_no), 422, "INVALID_INPUT")
    person = one(conn, "SELECT * FROM kg_person WHERE teacher=:t FOR UPDATE",
                 t=teacher)
    require(person is not None and person["active"], 404, "UNKNOWN_TEACHER")
    taken = one(conn, "SELECT 1 AS hit FROM kg_personal_op "
                      "WHERE teacher=:t AND op_no=:o FOR UPDATE",
                t=teacher, o=op_no)
    require(taken is None, 409, "OP_CONFLICT")
    legacy_hit = one(conn, "SELECT 1 AS hit FROM kg_version "
                           "WHERE plan_id=:p AND op_no=:o",
                     p=person["plan_id"], o=op_no)
    require(legacy_hit is None, 409, "OP_CONFLICT")
    plan = one(conn, "SELECT * FROM kg_personal_plan WHERE plan_id=:p "
                     "FOR UPDATE", p=plan_id)
    require(plan is not None, 404, "PLAN_NOT_FOUND")
    require(plan["teacher"] == teacher, 403, "PERMISSION_DENIED")
    require(not plan["is_work_day"], 409, "WORK_DAY_PROTECTED")
    require(not plan["deleted"], 409, "VERSION_CONFLICT")
    require(int(plan["head"]) == baseline, 409, "VERSION_CONFLICT")
    version = baseline + 1
    created = now()

    run(conn, """INSERT INTO kg_personal_version
        (plan_id, version, baseline, op_no, content_fp, size, body, deleted,
         created_at)
        VALUES (:p,:v,:b,:o,:f,0,'',1,:at)""",
        p=plan_id, v=version, b=baseline, o=op_no, f=EMPTY_FP, at=created)
    run(conn, "UPDATE kg_personal_plan SET head=:v, deleted=1 "
               "WHERE plan_id=:p", v=version, p=plan_id)
    position = _record_change(conn, plan_id=plan_id, teacher=teacher,
                              plan_date=plan["plan_date"], version=version,
                              baseline=baseline, op_no=op_no,
                              content_fp=EMPTY_FP, size=0, kind=KIND_DELETE)
    _insert_op(conn, teacher=teacher, op_no=op_no, plan_id=plan_id,
               plan_date=plan["plan_date"], kind=KIND_DELETE, origin="delete",
               baseline=baseline, result_version=version,
               content_fp=EMPTY_FP, position=position)
    return _receipt(plan_id, plan["plan_date"], version, baseline, op_no,
                    EMPTY_FP, position, KIND_DELETE)


def rotate_epoch(conn, *, teacher):
    """Trusted recovery switch: expire every old cursor for this teacher
    while keeping every change event so a fresh first page recovers from
    the beginning.  No HTTP entry."""

    require(type(teacher) is str and 0 < len(teacher) <= 64, 422, "INVALID_INPUT")
    row = one(conn, "SELECT * FROM kg_personal_epoch WHERE teacher=:t "
                    "FOR UPDATE", t=teacher)
    require(row is not None, 404, "PERSONAL_NOT_READY")
    epoch = secrets.token_hex(16)
    run(conn, "UPDATE kg_personal_epoch SET epoch=:e, updated_at=:at "
               "WHERE teacher=:t", e=epoch, at=now(), t=teacher)
    return {"schema": SCHEMA, "teacher": teacher, "epoch": epoch}


def register_routes(app, engine, origin, protection=None):
    """The P3d personal routes exist only on a personal_enabled app."""
    from ..p3_close.anchor import AnchorError

    def check(conn, request):
        auth = identity.attach_account(authenticate(
            conn, request.cookies.get("kg_session", ""),
            request.cookies.get("kg_device", ""),
            request.headers.get("x-kg-page", ""),
            class_of=identity.member_lookup(conn)), conn)
        if protection is not None:
            try:
                protection.verify_garden(conn)
            except AnchorError as exc:
                raise HTTPException(exc.status_code, exc.code)
        return auth

    @app.post("/api/web/personal/daily/versions")
    def save_personal_route(request: Request, data: dict):
        with engine.begin() as conn:
            return save_personal(conn, check(conn, request), data)

    @app.get("/api/web/personal/operations/{op_no}")
    def personal_operation(request: Request, op_no: str):
        with engine.begin() as conn:
            return get_personal_operation(conn, check(conn, request), op_no)

    @app.get("/api/web/personal/daily/{plan_id}/versions/{version}")
    def personal_version(request: Request, plan_id: str, version: int):
        with engine.begin() as conn:
            return get_personal_version(conn, check(conn, request), plan_id,
                                        version)

    @app.get("/api/web/personal/changes")
    def personal_changes(request: Request, cursor: str | None = None,
                         limit: int = 20):
        with engine.begin() as conn:
            return get_changes(conn, check(conn, request), cursor, limit)
