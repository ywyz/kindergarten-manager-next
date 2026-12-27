import base64
import hashlib
import hmac
import json
import re
import secrets
import time

from fastapi import HTTPException

from .db import one, run


def now():
    return time.time_ns() // 1_000_000


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def verifier(password, salt=None):
    salt = salt or secrets.token_hex(16)
    value = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000)
    return salt + ":" + value.hex()


def identity(person, device, generation, member_class=None):
    """Session identity; the trusted membership row overrides class_id so
    a self-selected class takes effect without touching the frozen preset
    row or its history."""
    result = {**{k: person[k] for k in (
        "teacher", "site", "kindergarten", "class_id", "profile_id", "editor_generation"
    )}, "device": device, "session_generation": generation, "date": person["work_day"]}
    if member_class:
        result["class_id"] = member_class
    return result


def binding(person, device, member_class=None):
    return digest(json.dumps(
        identity(person, device, 0, member_class), sort_keys=True))


def verify_fields(expires_at, interval_ms):
    """Top-level verification window appended to login and session JSON.

    verified_at is the garden's current verification instant, verify_due_at
    is min(verified_at + interval, expires_at).  expires_at is never
    extended here; a client without the new fields falls back to it.
    """
    verified_at = now()
    return {
        "verified_at": verified_at,
        "verify_interval_ms": int(interval_ms),
        "verify_due_at": min(verified_at + int(interval_ms), int(expires_at)),
    }


def key(master, slot, version):
    raw = hmac.digest(master, f"p26/recovery/{slot}/{version}".encode(), "sha256")
    return base64.b64encode(raw).decode("ascii")


def require(ok, status=403, code="WEB_SESSION_REVOKED"):
    if not ok:
        raise HTTPException(status, code)


def provision_person(conn, teacher, password, *, site="S1", kindergarten="甲园",
                     class_id="101", profile_id="PA", editor_generation=3,
                     date="2026-10-19", initial=("初稿", "修订", "基准")):
    """Trusted fixture only. No HTTP registration or admin route."""
    plan = secrets.token_hex(16)
    run(conn, """INSERT INTO kg_person VALUES
        (:t,:s,:k,:c,:p,:e,:d,:v,1,:plan,:head)""",
        t=teacher, s=site, k=kindergarten, c=class_id, p=profile_id,
        e=editor_generation, d=date, v=verifier(password), plan=plan, head=len(initial))
    for version, body in enumerate(initial, 1):
        run(conn, "INSERT INTO kg_version VALUES (:p,:v,:b,:o,:f,:body)",
            p=plan, v=version, b=version-1, o=f"seed{version}", f=digest(body), body=body)
    return plan


def provision_device(conn, device="W1", generation=6):
    pairing = secrets.token_urlsafe(32)
    run(conn, "INSERT INTO kg_device VALUES (:d,NULL,:p,1,:g)",
        d=device, p=digest(pairing), g=generation)
    return pairing


def _device_secret(master, origin, key_id):
    return hmac.digest(master, f"p26/device/v1/{origin}/{key_id}".encode(), "sha256")


def new_device_key(master, origin):
    # A fresh, unregistered handle only. Never accept a caller-selected id
    # here. No existing device secret can be fetched, even after logout.
    key_id = secrets.token_hex(32)
    return {"key_id": key_id, "material": base64.b64encode(
        _device_secret(master, origin, key_id)).decode("ascii")}


def _context(origin, key_id, action, teacher, pairing, guard):
    require(isinstance(key_id, str) and re.fullmatch("[0-9a-f]{64}", key_id))
    require(action in ("login", "authorize", "rotate", "confirm"))
    require(isinstance(teacher, str) and 0 < len(teacher) <= 256)
    require(isinstance(pairing, str) and len(pairing) <= 256)
    return digest(json.dumps([origin, key_id, action, teacher, digest(pairing), guard]))


def issue_challenge(conn, origin, data, guard):
    context = _context(origin, data.get("key_id"), data.get("action"), data.get("teacher"),
                       data.get("pairing", ""), guard)
    nonce = secrets.token_hex(32)
    run(conn, "DELETE FROM kg_challenge WHERE deadline<=:t", t=now())
    run(conn, "INSERT INTO kg_challenge VALUES (:n,:c,:t)",
        n=digest(nonce), c=context, t=now()+60000)
    return {"nonce": nonce}


def consume_challenge(engine, master, origin, signed, action, teacher, pairing="", guard=""):
    require(isinstance(signed, dict))
    key_id, nonce, tag = (signed.get(k) for k in ("key_id", "nonce", "signature"))
    context = _context(origin, key_id, action, teacher, pairing, guard)
    require(all(isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x) for x in (nonce, tag)))
    # Commit consumption independently: a denied login, conflict or rolled
    # back business transaction cannot make a nonce valid again.
    with engine.begin() as conn:
        removed = run(conn, """DELETE FROM kg_challenge WHERE nonce_hash=:n
            AND context_hash=:c AND deadline>:t""", n=digest(nonce), c=context, t=now())
        require(removed.rowcount == 1)
    expected = hmac.digest(_device_secret(master, origin, key_id),
                           ("p26-proof-v1:"+nonce).encode(), "sha256").hex()
    require(hmac.compare_digest(expected, tag))
    return key_id


def login(conn, teacher, password, proof, pairing, ttl, *, key_id=None,
          class_of=None):
    if pairing:
        require(not proof)
        device = one(conn, "SELECT * FROM kg_device WHERE pairing=:p FOR UPDATE",
                     p=digest(pairing))
        proof = secrets.token_urlsafe(32)
    elif key_id:
        device = one(conn, """SELECT d.* FROM kg_device d JOIN kg_browser b
            ON b.device=d.device WHERE b.key_id=:k FOR UPDATE""", k=key_id)
        # The authenticated key, not a surviving browser cookie, establishes
        # continuity. Rotate the transport credential for this generation.
        proof = secrets.token_urlsafe(32)
    else:
        device = one(conn, "SELECT * FROM kg_device WHERE proof=:p FOR UPDATE",
                     p=digest(proof))
    require(device and device["active"], 403, "WEB_DEVICE_REVOKED")
    registered = one(conn, "SELECT key_id FROM kg_browser WHERE device=:d FOR UPDATE",
                     d=device["device"])
    if registered:
        require(not pairing and key_id == registered["key_id"])
    elif key_id:
        require(pairing and not one(conn, "SELECT device FROM kg_browser WHERE key_id=:k FOR UPDATE",
                                    k=key_id))
    person = one(conn, "SELECT * FROM kg_person WHERE teacher=:t FOR UPDATE", t=teacher)
    require(person and person["active"] and hmac.compare_digest(
        person["verifier"], verifier(password, person["verifier"][:32])))
    member = class_of(person["teacher"]) if class_of else None
    name = device["device"]
    if pairing and key_id:
        run(conn, "INSERT INTO kg_browser(device,key_id) VALUES (:d,:k)", d=name, k=key_id)
    generation = device["generation"] + 1
    run(conn, """UPDATE kg_device SET pairing=NULL,proof=:p,generation=:g
        WHERE device=:d""", p=digest(proof), g=generation, d=name)
    scope = binding(person, name, member)
    run(conn, """INSERT INTO kg_scope VALUES (:slot,:t,:d,:b,1,NULL)
        ON DUPLICATE KEY UPDATE binding=binding""",
        slot=secrets.token_hex(16), t=teacher, d=name, b=scope)
    slot = one(conn, "SELECT slot FROM kg_scope WHERE binding=:b", b=scope)["slot"]
    token = secrets.token_urlsafe(32)
    run(conn, "INSERT INTO kg_session VALUES (:h,:s,:g,:e,0)",
        h=digest(token), s=slot, g=generation, e=now()+ttl)
    return token, proof


def authenticate(conn, token, proof, expected=None, class_of=None):
    require(token and proof, 401, "WEB_SESSION_REQUIRED")
    device = one(conn, "SELECT * FROM kg_device WHERE proof=:h FOR UPDATE", h=digest(proof))
    require(device and device["active"], 403, "WEB_DEVICE_REVOKED")
    row = one(conn, """SELECT s.*,r.teacher,r.binding,r.key_version,r.rotation
        FROM kg_session s JOIN kg_scope r ON r.slot=s.slot
        WHERE s.token_hash=:h AND r.device=:d FOR UPDATE""",
        h=digest(token), d=device["device"])
    require(row and not row["revoked"] and row["generation"] == device["generation"])
    person = one(conn, "SELECT * FROM kg_person WHERE teacher=:t FOR UPDATE", t=row["teacher"])
    member = class_of(person["teacher"]) if class_of and person else None
    require(person and person["active"] and row["binding"] == binding(person, device["device"], member))
    require(row["expires_at"] > now(), 401, "WEB_SESSION_REQUIRED")
    # A page pinned to a previous cookie must never act as the replacement user.
    guard = digest("page:" + token)
    require(expected is None or expected == guard)
    browser = one(conn, "SELECT key_id FROM kg_browser WHERE device=:d", d=device["device"])
    return dict(authenticated=True, boundary="kindergarten", guard=guard,
                device_key_id=browser["key_id"] if browser else None,
                identity=identity(person, device["device"], row["generation"], member),
                slot=row["slot"], key_version=row["key_version"], rotation_id=row["rotation"],
                expires_at=row["expires_at"], plan_id=person["plan_id"], head=person["head"])
