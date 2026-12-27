"""Private term cache. No journal writes, path names or caller-supplied URLs."""
import base64
import hashlib
import json
import re

from fastapi import HTTPException
from sqlalchemy import text


def require(ok):
    if not ok:
        raise ValueError("invalid material")


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value))
    return value


def sha(data):
    return hashlib.sha256(data).hexdigest()


def entries(doc):
    for row in doc["records"]:
        yield f"r:{row['record_id']}:{row['version']}", row, row["content_fp"]
    for row in doc["attachments"]:
        yield "a:" + row["attachment_id"], row, row["sha256"]


def validate(doc, class_id):
    identifier(doc["manifest_id"])
    require(all(isinstance(doc[k], list) for k in ("records", "attachments", "terms")))
    terms = {identifier(t["term_id"]): t["name"] for t in doc["terms"]}
    require(len(terms) == len(doc["terms"]) and identifier(doc["term_id"]) in terms
            and identifier(doc["current_term_id"]) in terms)
    config = doc["config"]
    require(config["class_id"] == class_id and all(isinstance(v, str) and v.strip()
            for v in (*terms.values(), config["term_name"], config["calendar"])))
    seen = set()
    for key, row, digest in entries(doc):
        require(key not in seen and re.fullmatch("[a-f0-9]{64}", digest))
        require(type(row["size"]) is int and row["size"] >= 0 and
                type(row["version"]) is int and row["version"] > 0)
        identifier(row["record_id"])
        if key.startswith("a:"):
            identifier(row["attachment_id"])
            require(f"r:{row['record_id']}:{row['version']}" in seen and
                    row["mime"] in ("image/png", "image/jpeg") and type(row["available"]) is bool)
            require(0 < row["size"] <= 16777216 or not row["available"])
        else:
            require("attachment_id" not in row and "available" not in row)
        seen.add(key)


def valid_bytes(row, digest, data):
    if data is None or len(data) != row["size"] or sha(data) != digest:
        return False
    if "attachment_id" not in row:
        data.decode("utf8")
        return True
    if row["mime"] == "image/png":
        return data.startswith(bytes.fromhex("89504e470d0a1a0a")) and data[-8:-4] == b"IEND"
    return data.startswith(bytes.fromhex("ffd8ff")) and data.endswith(bytes.fromhex("ffd9"))


class Materials:
    def __init__(self, engine, owner, class_id, guard, request, verify):
        self.engine, self.owner, self.class_id = engine, owner, class_id
        self.guard, self.request, self.verify = guard, request, verify

    def _load(self, term):
        where = "term=:t" if term else "current_term=1"
        with self.engine.connect() as db:
            row = db.execute(text("SELECT document,digest FROM copy_manifest WHERE owner=:o AND "+where),
                             dict(o=self.owner, t=term)).first()
        if not row:
            return None
        require(sha(row.document.encode()) == row.digest)
        doc = json.loads(row.document)
        validate(doc, self.class_id)
        require(doc["term_id"] == (term or doc["current_term_id"]))
        return doc

    def _manifest(self, term):
        self.guard()
        doc = self.request("offline/manifest" + ("?term_id="+identifier(term) if term else ""))
        self.guard()
        validate(doc, self.class_id)
        require(doc["term_id"] == (term or doc["current_term_id"]))
        raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        current = doc["term_id"] == doc["current_term_id"]
        # Recheck the live relationship before accepting a delayed response.
        session = self.verify()
        if current:
            versions = [r["version"] for r in doc["records"] if r["record_id"] == session["plan_id"]]
            require(len(versions) == session["head"] and max(versions) == session["head"])
        with self.engine.begin() as db:
            if current:
                db.execute(text("UPDATE copy_manifest SET current_term=0 WHERE owner=:o AND current_term=1 AND term<>:t"),
                           dict(o=self.owner, t=doc["term_id"]))
            db.execute(text("""INSERT INTO copy_manifest VALUES (:o,:t,:c,:d,:h)
                ON CONFLICT(owner,term) DO UPDATE SET document=excluded.document,digest=excluded.digest,
                current_term=excluded.current_term WHERE digest<>excluded.digest OR current_term<>excluded.current_term"""),
                       dict(o=self.owner, t=doc["term_id"], c=int(current), d=raw, h=sha(raw.encode())))
            self.guard()
        return doc

    def _read(self, term, key, row, digest):
        with self.engine.connect() as db:
            data = db.scalar(text("""SELECT payload FROM copy_material
                WHERE owner=:o AND term=:t AND item=:i AND digest=:h"""),
                             dict(o=self.owner, t=term, i=key, h=digest))
        return data if valid_bytes(row, digest, data) else None

    def _fetch(self, term, key, row, digest):
        image = key.startswith("a:")
        path = ("attachments/"+row["attachment_id"] if image else
                f"records/{row['record_id']}/versions/{row['version']}")
        self.guard()
        answer = self.request("offline/"+path)
        self.guard()
        fields = ("record_id", "version", "size") + (("attachment_id", "mime", "sha256", "available")
                                                     if image else ("content_fp",))
        require(all(type(answer[k]) is type(row[k]) and answer[k] == row[k] for k in fields))
        data = base64.b64decode(answer["data_b64"], validate=True) if image else answer["body"].encode("utf8")
        require(valid_bytes(row, digest, data))
        self.verify()
        with self.engine.begin() as db:
            db.execute(text("INSERT OR REPLACE INTO copy_material VALUES (:o,:t,:i,:h,:v)"),
                       dict(o=self.owner, t=term, i=key, h=digest, v=data))
            self.guard()
        require(self._read(term, key, row, digest) == data)

    def prepare(self, term='', item='', manifest='', automatic=False, catalog=False):
        doc = self._manifest(term)
        if catalog:
            return ""
        if manifest and doc["manifest_id"] != manifest:
            return "changed"
        count = 0
        found = False
        for key, row, digest in entries(doc):
            if (automatic and key.startswith("a:")) or (item and item != key):
                continue
            found = True
            if not row.get("available", True) or self._read(doc["term_id"], key, row, digest) is not None:
                continue
            self._fetch(doc["term_id"], key, row, digest)
            count += 1
            # Yield the controller lock between batches for input and verification.
            if count >= (4 if automatic else 1):
                break
        require(not item or found)
        return ""

    def view(self, term='', item='', manifest=''):
        current = self._load('')
        if not current:
            return None
        term = term or current["term_id"]
        if term not in {t["term_id"] for t in current["terms"]}:
            raise HTTPException(409, "COPY_CHANGED")
        doc = current if term == current["term_id"] else self._load(term)
        result = dict(terms=current["terms"], term_id=term, current_term_id=current["term_id"],
                      items=[], complete=False, done=0)
        if not doc:
            return result
        result.update(config=doc["config"], manifest_id=doc["manifest_id"])
        if manifest and manifest != doc["manifest_id"]:
            raise HTTPException(409, "COPY_CHANGED")
        for key, row, digest in entries(doc):
            available = row.get("available", True)
            data = self._read(term, key, row, digest) if available else None
            status = "missing" if not available else "pending" if data is None else "ready"
            result["items"].append(dict(row, key=key, status=status))
            if data is not None:
                result["done"] += 1
                if item == key:
                    result["opened"] = (dict(key=key, mime=row["mime"], data_b64=base64.b64encode(data).decode())
                                        if key.startswith("a:") else dict(key=key, body=data.decode()))
        result["complete"] = bool(result["items"]) and result["done"] == len(result["items"])
        self.guard()
        return result
