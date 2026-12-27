import re
import secrets

from .db import one, run
from .security import digest, key, require


def recovery(conn, auth, master, action, data):
    slot, version = auth["slot"], auth["key_version"]
    rotation = auth["rotation_id"]
    require(data.get("slot") == slot and type(data.get("key_version")) is int
            and data["key_version"] == version,
            409, "GRANT_CHANGED")
    if action == "rotate" and not rotation:
        rotation = secrets.token_hex(16)
        version += 1
        run(conn, "UPDATE kg_scope SET key_version=:v,rotation=:r WHERE slot=:s",
            v=version, r=rotation, s=slot)
    elif action == "confirm":
        require(rotation and rotation == data.get("rotation_id"), 409, "GRANT_CHANGED")
        run(conn, "UPDATE kg_scope SET rotation=NULL WHERE slot=:s", s=slot)
        return {"confirmed": True, "key_version": version}
    else:
        require(action in ("authorize", "rotate"), 404, "UNKNOWN_ACTION")
    generations = list(run(conn, "SELECT generation FROM kg_session WHERE slot=:s",
                           s=slot).scalars())
    require(data.get("source_generation", auth["identity"]["session_generation"]) in generations)
    result = dict(slot=slot, alg="A256GCM", key_version=version, rotation_id=rotation,
                  key_b64=key(master, slot, version), expires_at=auth["expires_at"],
                  source_generations=generations, identity=auth["identity"])
    if rotation:
        result["old_key_b64"] = key(master, slot, version-1)
    return result


def read_version(conn, auth, *, op=None, version=None, plan=None):
    if op is not None:
        row = one(conn, """SELECT plan_id,version,baseline,op_no,content_fp FROM kg_version
            WHERE plan_id=:p AND op_no=:o""", p=auth["plan_id"], o=op)
        if not row:
            return {"status": "unknown"}
    else:
        require(plan == auth["plan_id"])
        row = one(conn, "SELECT * FROM kg_version WHERE plan_id=:p AND version=:v",
                  p=plan, v=version)
        require(row, 404, "VERSION_NOT_FOUND")
    return dict(row, status="matched", result_version=row["version"])


def save_version(conn, auth, data, *, personal=False):
    # authenticate holds the owner row lock until the enclosing transaction commits.
    require(data.get("plan_id") == auth["plan_id"] and data.get("identity") == auth["identity"])
    require(type(data.get("key_version")) is int and data["key_version"] == auth["key_version"],
            409, "GRANT_CHANGED")
    op, base, body = (data.get(k) for k in ("op_no", "baseline", "body"))
    require(isinstance(body, str) and 0 < len(body) <= 100000 and
            type(base) is int and 1 <= base < 2**53-1 and isinstance(op, str) and
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", op), 422, "INVALID_INPUT")
    fp = digest(body)
    require(data.get("content_fp") == fp, 422, "INVALID_CONTENT")
    if personal:
        from . import plan_records
        plan_records.legacy_precheck(conn, auth)
        plan_records.legacy_op_guard(conn, auth, op=op, baseline=base,
                                     content_fp=fp)
    previous = read_version(conn, auth, op=op)
    if previous["status"] == "matched":
        require(previous["baseline"] == base and previous["content_fp"] == fp,
                409, "OP_CONFLICT")
        return previous
    require(base == auth["head"], 409, "VERSION_CONFLICT")
    run(conn, "INSERT INTO kg_version VALUES (:p,:v,:b,:o,:f,:body)",
        p=auth["plan_id"], v=base+1, b=base, o=op, f=fp, body=body)
    run(conn, "UPDATE kg_person SET head=:v WHERE plan_id=:p", v=base+1, p=auth["plan_id"])
    if personal:
        plan_records.legacy_save_recorded(conn, auth, op=op, baseline=base,
                                          content_fp=fp, body=body)
    return read_version(conn, auth, op=op)
