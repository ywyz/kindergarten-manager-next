"""The controlled synthetic protection manifest.

Sample private file (absolute path in ``KGM_P3C_MANIFEST``)::

    {
      "schema": 1,
      "generation": "<32 lowercase hex, rotated only through the trusted
                     rebind command after a verified restore>",
      "instance_uuid": "<the MySQL @@server_uuid of the one shared instance>",
      "collab_database": "<collaboration 0015+0016+0017 database>",
      "kindergarten_database": "<kindergarten 0001..0004+0005 database>",
      "school_id": "<32 lowercase hex collaboration school uuid>",
      "features": {"personal_enabled": true},
      "mappings": [
        {"teacher_id": "<32 hex collaboration teacher>",
         "account": "<kg_account login name>",
         "site": "<kg site>", "kindergarten": "<kg garden>",
         "teacher": "<kg_person stable teacher>", "profile_id": "<profile>"}
      ]
    }

The manifest distinguishes allowed mappings from completed associations:
completed rows live only in the two databases (``garden_links`` /
``kg_garden_link``).  It is read by the services at startup, never sent by a
client and never accepted from a request body; names are never used to
guess an identity.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

MANIFEST_ENV = "KGM_P3C_MANIFEST"
_HEX32 = re.compile(r"[0-9a-f]{32}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_]{1,64}")
_TOP_KEYS = frozenset((
    "schema", "generation", "instance_uuid", "collab_database",
    "kindergarten_database", "school_id", "features", "mappings",
))
_FEATURE_KEYS = frozenset(("personal_enabled",))
_MAPPING_KEYS = frozenset((
    "teacher_id", "account", "site", "kindergarten", "teacher", "profile_id",
))


def manifest_fingerprint(manifest) -> str:
    payload = json.dumps(manifest, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _text(value, limit=64):
    return (type(value) is str and 0 < len(value) <= limit
            and value == value.strip())


def validate_manifest(manifest) -> dict:
    if type(manifest) is not dict or set(manifest) != _TOP_KEYS:
        raise RuntimeError("KGM_P3C_MANIFEST structure invalid")
    if type(manifest["schema"]) is not int or manifest["schema"] != 1:
        raise RuntimeError("KGM_P3C_MANIFEST schema unsupported")
    if not _HEX32.fullmatch(manifest.get("generation") or ""):
        raise RuntimeError("KGM_P3C_MANIFEST generation invalid")
    if not _text(manifest.get("instance_uuid"), 128):
        raise RuntimeError("KGM_P3C_MANIFEST instance invalid")
    for key in ("collab_database", "kindergarten_database"):
        if not _IDENTIFIER.fullmatch(manifest.get(key) or ""):
            raise RuntimeError("KGM_P3C_MANIFEST database name invalid")
    if manifest["collab_database"] == manifest["kindergarten_database"]:
        raise RuntimeError("KGM_P3C_MANIFEST databases must differ")
    if not _HEX32.fullmatch(manifest.get("school_id") or ""):
        raise RuntimeError("KGM_P3C_MANIFEST school invalid")
    features = manifest.get("features")
    if (type(features) is not dict or set(features) != _FEATURE_KEYS
            or type(features["personal_enabled"]) is not bool):
        raise RuntimeError("KGM_P3C_MANIFEST features invalid")
    mappings = manifest.get("mappings")
    if type(mappings) is not list:
        raise RuntimeError("KGM_P3C_MANIFEST mappings invalid")
    seen_teacher, seen_account, seen_garden = set(), set(), set()
    for entry in mappings:
        if type(entry) is not dict or set(entry) != _MAPPING_KEYS:
            raise RuntimeError("KGM_P3C_MANIFEST mapping structure invalid")
        if not _HEX32.fullmatch(entry.get("teacher_id") or ""):
            raise RuntimeError("KGM_P3C_MANIFEST mapping teacher invalid")
        for key in ("account", "site", "kindergarten", "teacher",
                    "profile_id"):
            if not _text(entry.get(key)):
                raise RuntimeError("KGM_P3C_MANIFEST mapping field invalid")
        garden_teacher = (entry["site"], entry["kindergarten"],
                          entry["teacher"])
        if (entry["teacher_id"] in seen_teacher
                or entry["account"] in seen_account
                or garden_teacher in seen_garden):
            raise RuntimeError("KGM_P3C_MANIFEST mapping duplicate")
        seen_teacher.add(entry["teacher_id"])
        seen_account.add(entry["account"])
        seen_garden.add(garden_teacher)
    return manifest


def manifest_path_value(path=None) -> str:
    """Validate and return the private manifest file path (never contents)."""
    value = path if path is not None else os.environ.get(MANIFEST_ENV, "")
    if not value:
        raise RuntimeError(f"{MANIFEST_ENV} is required")
    file = Path(value)
    if not file.is_absolute() or not file.is_file():
        raise RuntimeError(f"{MANIFEST_ENV} must be an existing absolute file")
    if str(file.resolve()) != str(file):
        raise RuntimeError(f"{MANIFEST_ENV} must not contain links")
    info = file.stat()
    if hasattr(os, "getuid"):
        if info.st_uid != os.getuid():
            raise RuntimeError(f"{MANIFEST_ENV} must be owned by self")
        if info.st_mode & 0o077:
            raise RuntimeError(f"{MANIFEST_ENV} must be private")
    return str(file)


def load_manifest(path=None) -> dict:
    """Read and validate the private manifest file; never echo its values."""
    file = Path(manifest_path_value(path))
    try:
        manifest = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{MANIFEST_ENV} unreadable") from exc
    return validate_manifest(manifest)


def mapping_for(manifest, *, teacher_ref=None, account=None) -> dict | None:
    for entry in manifest["mappings"]:
        if teacher_ref is not None and entry["teacher_id"] == teacher_ref:
            return entry
        if account is not None and entry["account"] == account:
            return entry
    return None
