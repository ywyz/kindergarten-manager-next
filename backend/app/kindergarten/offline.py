"""P2.4/P3.3 offline scope and downloads for the kindergarten service.

The manifest is computed server-side from the authenticated session: the
current term reads the real kg_version rows of the teacher's plan
(record_id = plan_id), and past-term text and original images exist only
as trusted fixture presets.  Every access goes through the same session,
device guard and class chain as P2.6; ids, sizes, digests and availability
are validated from stored bytes.  No product route writes teaching content
and no teaching data is hardcoded here.
"""

import base64
import hashlib
import json
import re

from fastapi import HTTPException, Request

from . import identity
from .db import one, run
from .security import authenticate, require

ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
MIMES = ("image/png", "image/jpeg")


def _valid_id(value):
    return isinstance(value, str) and bool(ID_PATTERN.fullmatch(value))


def digest_text(body):
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _text_size(body):
    return len(body.encode("utf-8"))


def _valid_version(version):
    return type(version) is int and version >= 1


# ---- trusted presets for assembly/tests; never product write routes ----

def provision_term(conn, *, site, kindergarten, term_id, name, calendar,
                   current=False):
    """Preset one term of a garden with its synthetic calendar."""
    require(_valid_id(term_id), 422, "INVALID_INPUT")
    require(type(name) is str and 0 < len(name) <= 64
            and type(calendar) is str and 0 < len(calendar) <= 4000,
            422, "INVALID_INPUT")
    if current:
        taken = one(conn, "SELECT term_id FROM kg_term WHERE site=:s "
                          "AND kindergarten=:k AND is_current=1",
                    s=site, k=kindergarten)
        require(taken is None, 409, "TERM_ALREADY_CURRENT")
    run(conn, "INSERT INTO kg_term VALUES (:t,:s,:k,:n,:c,:cur)",
        t=term_id, s=site, k=kindergarten, n=name, c=calendar,
        cur=1 if current else 0)
    return {"term_id": term_id, "name": name, "current": bool(current)}


def provision_offline_record(conn, *, term_id, record_id, version, teacher,
                             body):
    """Preset one past-term text version owned by the teacher."""
    require(_valid_id(record_id) and _valid_version(version),
            422, "INVALID_INPUT")
    require(type(body) is str and 0 < len(body) <= 100000, 422, "INVALID_INPUT")
    fp = digest_text(body)
    size = _text_size(body)
    run(conn, "INSERT INTO kg_offline_record VALUES "
        "(:r,:v,:t,:term,:f,:s,:b)",
        r=record_id, v=version, t=teacher, term=term_id, f=fp, s=size, b=body)
    return {"record_id": record_id, "version": version,
            "content_fp": fp, "size": size}


def provision_offline_attachment(conn, *, attachment_id, term_id, record_id,
                                 version, teacher, mime, data, available=True):
    """Preset one original image attachment bound to a record version."""
    require(_valid_id(attachment_id) and _valid_id(record_id)
            and _valid_version(version), 422, "INVALID_INPUT")
    require(mime in MIMES and isinstance(data, (bytes, bytearray)),
            422, "INVALID_INPUT")
    data = bytes(data)
    sha = digest_bytes(data)
    run(conn, "INSERT INTO kg_offline_attachment VALUES "
        "(:a,:t,:term,:r,:v,:m,:s,:h,:av,:d)",
        a=attachment_id, t=teacher, term=term_id, r=record_id, v=version,
        m=mime, s=len(data), h=sha, av=1 if available else 0, d=data)
    return {"attachment_id": attachment_id, "record_id": record_id,
            "version": version, "mime": mime, "size": len(data),
            "sha256": sha, "available": bool(available)}


# ---- manifest and downloads ----

def _terms(conn, site, kindergarten):
    return [dict(row) for row in run(
        conn, "SELECT term_id, name FROM kg_term WHERE site=:s AND "
              "kindergarten=:k ORDER BY term_id",
        s=site, k=kindergarten).mappings()]


def manifest_for(conn, auth, term_id=None):
    ident = auth["identity"]
    site, garden = ident["site"], ident["kindergarten"]
    current = one(conn, "SELECT * FROM kg_term WHERE site=:s AND "
                        "kindergarten=:k AND is_current=1",
                  s=site, k=garden)
    require(current is not None, 404, "TERM_NOT_FOUND")
    if term_id is None:
        term = current
    else:
        require(_valid_id(term_id), 422, "INVALID_INPUT")
        term = one(conn, "SELECT * FROM kg_term WHERE term_id=:t", t=term_id)
        require(term is not None, 404, "TERM_NOT_FOUND")
        require(term["site"] == site and term["kindergarten"] == garden,
                403, "PERMISSION_DENIED")
    records = []
    if term["is_current"]:
        plan_id = auth["plan_id"]
        rows = run(conn, "SELECT version, body FROM kg_version "
                         "WHERE plan_id=:p ORDER BY version",
                   p=plan_id).mappings()
        for row in rows:
            records.append({"record_id": plan_id,
                            "version": int(row["version"]),
                            "content_fp": digest_text(row["body"]),
                            "size": _text_size(row["body"])})
    else:
        rows = run(conn, "SELECT record_id, version, body FROM "
                         "kg_offline_record WHERE teacher=:t AND term_id=:tid "
                         "ORDER BY record_id, version",
                   t=ident["teacher"], tid=term["term_id"]).mappings()
        for row in rows:
            records.append({"record_id": row["record_id"],
                            "version": int(row["version"]),
                            "content_fp": digest_text(row["body"]),
                            "size": _text_size(row["body"])})
    attachments = []
    rows = run(conn, "SELECT attachment_id, record_id, version, mime, size, "
                     "sha256, available FROM kg_offline_attachment "
                     "WHERE teacher=:t AND term_id=:tid ORDER BY attachment_id",
               t=ident["teacher"], tid=term["term_id"]).mappings()
    for row in rows:
        attachments.append({"attachment_id": row["attachment_id"],
                            "record_id": row["record_id"],
                            "version": int(row["version"]),
                            "mime": row["mime"], "size": int(row["size"]),
                            "sha256": row["sha256"],
                            "available": bool(row["available"])})
    payload = {
        "term_id": term["term_id"],
        "current_term_id": current["term_id"],
        "terms": _terms(conn, site, garden),
        "config": {"class_id": ident["class_id"],
                   "term_name": term["name"],
                   "calendar": term["calendar"]},
        "records": records,
        "attachments": attachments,
    }
    manifest_id = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"),
                   ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {"manifest_id": manifest_id, **payload}


def _record_view(record_id, version, body):
    return {"record_id": record_id, "version": int(version), "body": body,
            "content_fp": digest_text(body), "size": _text_size(body)}


def get_record(conn, auth, record_id, version):
    require(_valid_id(record_id) and _valid_version(version),
            422, "INVALID_INPUT")
    ident = auth["identity"]
    if record_id == auth["plan_id"]:
        row = one(conn, "SELECT version, body FROM kg_version "
                        "WHERE plan_id=:p AND version=:v",
                  p=record_id, v=version)
        require(row is not None, 404, "RECORD_NOT_FOUND")
        return _record_view(record_id, version, row["body"])
    row = one(conn, """SELECT r.*, t.site, t.kindergarten
        FROM kg_offline_record r JOIN kg_term t ON t.term_id = r.term_id
        WHERE r.record_id=:r AND r.version=:v""", r=record_id, v=version)
    if row is None:
        other = one(conn, "SELECT teacher FROM kg_person WHERE plan_id=:p",
                    p=record_id)
        if other is not None:
            raise HTTPException(403, "PERMISSION_DENIED")
        raise HTTPException(404, "RECORD_NOT_FOUND")
    if (row["teacher"] != ident["teacher"]
            or row["site"] != ident["site"]
            or row["kindergarten"] != ident["kindergarten"]):
        raise HTTPException(403, "PERMISSION_DENIED")
    return _record_view(record_id, version, row["body"])


def get_attachment(conn, auth, attachment_id):
    require(_valid_id(attachment_id), 422, "INVALID_INPUT")
    ident = auth["identity"]
    row = one(conn, """SELECT a.*, t.site, t.kindergarten
        FROM kg_offline_attachment a JOIN kg_term t ON t.term_id = a.term_id
        WHERE a.attachment_id=:i""", i=attachment_id)
    if row is None:
        raise HTTPException(404, "ATTACHMENT_NOT_FOUND")
    if (row["teacher"] != ident["teacher"]
            or row["site"] != ident["site"]
            or row["kindergarten"] != ident["kindergarten"]):
        raise HTTPException(403, "PERMISSION_DENIED")
    if not row["available"]:
        raise HTTPException(404, "ATTACHMENT_MISSING")
    data = row["data"]
    if isinstance(data, str):
        data = data.encode("latin-1")
    if (row["mime"] not in MIMES or len(data) != int(row["size"])
            or digest_bytes(data) != row["sha256"]):
        raise HTTPException(409, "ATTACHMENT_CORRUPT")
    return {"attachment_id": attachment_id, "record_id": row["record_id"],
            "version": int(row["version"]), "mime": row["mime"],
            "size": int(row["size"]), "sha256": row["sha256"],
            "available": True,
            "data_b64": base64.b64encode(data).decode("ascii")}


def register_routes(app, engine, origin):
    def check(conn, request):
        return identity.attach_account(authenticate(
            conn, request.cookies.get("kg_session", ""),
            request.cookies.get("kg_device", ""),
            request.headers.get("x-kg-page", ""),
            class_of=identity.member_lookup(conn)), conn)

    @app.get("/api/web/offline/manifest")
    def offline_manifest(request: Request, term_id: str | None = None):
        with engine.begin() as conn:
            return manifest_for(conn, check(conn, request), term_id)

    @app.get("/api/web/offline/records/{record_id}/versions/{version}")
    def offline_record(request: Request, record_id: str, version: int):
        with engine.begin() as conn:
            return get_record(conn, check(conn, request), record_id, version)

    @app.get("/api/web/offline/attachments/{attachment_id}")
    def offline_attachment(request: Request, attachment_id: str):
        with engine.begin() as conn:
            return get_attachment(conn, check(conn, request), attachment_id)
