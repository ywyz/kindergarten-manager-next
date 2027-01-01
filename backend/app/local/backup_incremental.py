"""Incremental backup container built on the reviewed Format 1 snapshot.

An incremental file is a small, bounded header plus a ZIP payload containing:

* ``delta.json`` — the parent/current internal identities, the current full
  manifest, the changed-file list, deletions, and the SQLite page-delta
  descriptor;
* ``db/kindergarten.db`` only when a whole-database fallback is required;
* ``db/pages/<n>`` — only changed SQLite page images for the normal page
  delta (an unchanged database therefore stores no database bytes at all);
* ``resources/<path>`` — only new or changed managed files.

Large photos and unchanged database pages are not copied.  Materialisation
starts from the verified parent, applies deletions, changed files and the
page delta (including extension/truncation), and writes a normal Format 1
full package that the existing restore reader validates.  The parent
binding is the internal manifest identity (snapshot id, source identity,
database digest and resource digests), never the container-byte digest: a
full package materialised by an earlier incremental has a new encryption salt
and therefore different container bytes, but the same internal identity.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import struct
import threading
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from app.local import backup_format, backup_fs, backup_validate

_MAGIC = b"KGMDLT1\0"
_VERSION = 1
_HEADER_LEN = 128
_HEADER = struct.Struct("<8sHBBHIQ32s12s32s26s")
_META_MAX = 1024 * 1024
_DELTA_NAME = "delta.json"
_DB_NAME = backup_format.DATABASE_NAME
_DB_PAGES = "db/pages"
_PAGE_SIZE_DEFAULT = 4096
_DB_PAGE_DIFF_MAX = 8192
_LEGACY_O_COMMIT = "e4e3cda98b0d69048f89131956403251a1499143"
_LEGACY_V_COMMIT = "505051094fd878ccd34d48835631b3f65908cb6b"
_LEGACY_SOURCE_REVISION = "20261129_0029_local_collaboration_hint"
_LEGACY_TARGET_REVISION = "20261201_0030_local_weekly_domain"
_CHUNK = 1024 * 1024
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_DEVICE_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


class IncrementalBackupError(backup_format.BackupFormatError):
    pass


def _error(code: str, message: str) -> IncrementalBackupError:
    return IncrementalBackupError(code, message)


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise _error("BACKUP_CANCELLED", "备份已取消")


def _safe_name(name: str) -> str:
    if not isinstance(name, str) or not name or name in (".", ".."):
        raise _error("BACKUP_PARENT_NAME_INVALID", "前序备份文件名不合法")
    if "/" in name or "\\" in name or ":" in name or name.endswith((".", " ")):
        raise _error("BACKUP_PARENT_NAME_INVALID", "前序备份文件名不合法")
    if name.split(".", 1)[0].lower() in _DEVICE_NAMES:
        raise _error("BACKUP_PARENT_NAME_INVALID", "前序备份文件名不合法")
    return name


def _safe_member(path: str) -> PurePosixPath:
    if not isinstance(path, str) or not path or "\x00" in path or "\\" in path or ":" in path:
        raise _error("BACKUP_DELTA_PATH_INVALID", "增量成员路径不合法")
    member = PurePosixPath(path)
    if member.is_absolute() or any(
        part in ("", ".", "..") or part.endswith((".", " ")) for part in path.split("/")
    ):
        raise _error("BACKUP_DELTA_PATH_INVALID", "增量成员路径不合法")
    if any(part.split(".", 1)[0].lower() in _DEVICE_NAMES for part in member.parts):
        raise _error("BACKUP_DELTA_PATH_INVALID", "增量成员路径不合法")
    return member


def _identity(manifest: dict[str, Any]) -> str:
    """Stable identity of the snapshot content, independent of container salt."""
    database = manifest.get("database") if isinstance(manifest, dict) else None
    resources = manifest.get("resources") if isinstance(manifest, dict) else None
    database = database if isinstance(database, dict) else {}
    rows = []
    if isinstance(resources, list):
        for entry in resources:
            if not isinstance(entry, dict):
                continue
            rows.append(
                [
                    str(entry.get("path", "")),
                    int(entry.get("bytes", 0)),
                    str(entry.get("sha256", "")),
                ]
            )
    rows.sort(key=lambda row: row[0])
    payload = {
        "snapshot_id": manifest.get("snapshot_id") if isinstance(manifest, dict) else None,
        "source_identity": manifest.get("source_identity") if isinstance(manifest, dict) else None,
        "database": {
            "bytes": int(database.get("bytes", -1)),
            "sha256": str(database.get("sha256", "")),
        },
        "resources": rows,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _metadata_bytes(metadata: dict[str, Any]) -> bytes:
    raw = json.dumps(
        metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(raw) > _META_MAX:
        raise _error("BACKUP_HEADER_INVALID", "增量备份头超过上限")
    return raw


def _header_digest(header: bytearray, meta: bytes) -> bytes:
    # The digest field is bytes 70..102, after the fixed header prefix,
    # metadata length, payload length, salt and nonce.
    clear = bytearray(header)
    clear[70:102] = b"\0" * 32
    return hashlib.sha256(bytes(clear) + meta).digest()


def _encode_header(
    *,
    mode: int,
    payload_len: int,
    salt: bytes,
    nonce: bytes,
    meta: bytes,
) -> bytes:
    if mode not in (backup_format.MODE_PLAINTEXT, backup_format.MODE_PASSWORD):
        raise _error("BACKUP_MODE_INVALID", "备份模式不合法")
    if payload_len < 0 or payload_len > backup_format.MAX_TOTAL_BYTES:
        raise _error("BACKUP_SIZE_INVALID", "增量载荷超过上限")
    header = bytearray(
        _HEADER.pack(
            _MAGIC,
            _VERSION,
            mode,
            0,
            _HEADER_LEN,
            len(meta),
            payload_len,
            salt.ljust(32, b"\0")[:32],
            nonce.ljust(12, b"\0")[:12],
            b"\0" * 32,
            b"\0" * 26,
        )
    )
    digest = _header_digest(header, meta)
    header[70:102] = digest
    if len(header) != _HEADER_LEN:
        raise _error("BACKUP_HEADER_INVALID", "增量备份头长度不合法")
    return bytes(header)


def _parse_header(raw: bytes, *, file_size: int | None = None):
    if len(raw) != _HEADER_LEN:
        raise _error("BACKUP_HEADER_INVALID", "增量备份头长度不合法")
    try:
        (
            magic,
            version,
            mode,
            flags,
            header_len,
            meta_len,
            payload_len,
            salt,
            nonce,
            digest,
            _reserved,
        ) = _HEADER.unpack(raw)
    except struct.error as exc:
        raise _error("BACKUP_HEADER_INVALID", "增量备份头无法解析") from exc
    if magic != _MAGIC:
        raise _error("BACKUP_MAGIC_INVALID", "不是增量备份")
    if version != _VERSION or flags != 0 or header_len != _HEADER_LEN:
        raise _error("BACKUP_FORMAT_UNSUPPORTED", "增量备份版本不支持")
    if mode not in (backup_format.MODE_PLAINTEXT, backup_format.MODE_PASSWORD):
        raise _error("BACKUP_MODE_INVALID", "备份模式不合法")
    if meta_len <= 0 or meta_len > _META_MAX:
        raise _error("BACKUP_HEADER_INVALID", "增量备份头长度不合法")
    if payload_len < 0 or payload_len > backup_format.MAX_TOTAL_BYTES:
        raise _error("BACKUP_SIZE_INVALID", "增量载荷超过上限")
    if mode == backup_format.MODE_PLAINTEXT:
        if salt != b"\0" * 32 or nonce != b"\0" * 12:
            raise _error("BACKUP_HEADER_INVALID", "明文增量头保留字段不合法")
    elif salt == b"\0" * 32 or nonce == b"\0" * 12:
        raise _error("BACKUP_HEADER_INVALID", "加密增量头缺少盐或 nonce")
    expected = _HEADER_LEN + meta_len + payload_len
    if mode == backup_format.MODE_PASSWORD:
        expected += backup_format.TAG_LEN
    if expected > backup_format.MAX_TOTAL_BYTES:
        raise _error("BACKUP_SIZE_INVALID", "增量文件总长度超过上限")
    if file_size is not None and file_size != expected:
        raise _error("BACKUP_SIZE_INVALID", "增量文件总长度不匹配")
    return {
        "mode": mode,
        "meta_len": meta_len,
        "payload_len": payload_len,
        "salt": salt if mode == backup_format.MODE_PASSWORD else b"",
        "nonce": nonce if mode == backup_format.MODE_PASSWORD else b"",
        "header": raw,
        "expected_size": expected,
    }


def _read_header_and_meta(path: Path):
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            raw = handle.read(_HEADER_LEN)
            parsed = _parse_header(raw, file_size=size)
            meta_raw = handle.read(parsed["meta_len"])
    except OSError as exc:
        raise _error("BACKUP_READ_FAILED", "无法读取增量备份") from exc
    if len(meta_raw) != parsed["meta_len"]:
        raise _error("BACKUP_TRUNCATED", "增量备份头被截断")
    if _header_digest(bytearray(raw), meta_raw) != raw[70:102]:
        raise _error("BACKUP_HEADER_DIGEST", "增量备份头校验失败")
    try:
        metadata = backup_validate.parse_manifest_json(meta_raw)
    except backup_validate.BackupValidationError as exc:
        raise _error("BACKUP_HEADER_INVALID", "增量备份元数据无法解析") from exc
    if (
        not isinstance(metadata, dict)
        or set(metadata) != {
            "kind", "parent_name", "parent_identity", "current_identity",
            "created_at", "files", "deletions",
        }
        or metadata["kind"] != "incremental"
        or any(type(metadata[key]) is not int or metadata[key] < 0 for key in ("files", "deletions"))
        or any(
            not isinstance(metadata[key], str) or not metadata[key]
            for key in ("parent_name", "parent_identity", "current_identity", "created_at")
        )
    ):
        raise _error("BACKUP_HEADER_INVALID", "增量备份元数据不完整")
    return parsed, metadata


class _NullWriter:
    def write(self, _data: bytes) -> int:
        return len(_data)


def _decrypt_to_zip(
    path: Path,
    parsed: dict[str, Any],
    metadata: dict[str, Any],
    *,
    password: str | None,
    target: Path,
    cancel: threading.Event | None,
) -> None:
    mode = parsed["mode"]
    if mode == backup_format.MODE_PASSWORD:
        if not isinstance(password, str) or not password:
            raise _error("BACKUP_PASSWORD_REQUIRED", "加密增量备份必须提供密码")
        key = backup_format.derive_key(password, parsed["salt"])
        tag = b""
        with path.open("rb") as source:
            source.seek(_HEADER_LEN + parsed["meta_len"] + parsed["payload_len"])
            tag = source.read(backup_format.TAG_LEN)
        if len(tag) != backup_format.TAG_LEN:
            raise _error("BACKUP_TRUNCATED", "增量备份认证标签缺失")
        aad = parsed["header"] + json.dumps(
            metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        with path.open("rb") as source, open(
            backup_fs.extended(target), "wb"
        ) as out:
            source.seek(_HEADER_LEN + parsed["meta_len"])
            try:
                backup_format.decrypt_payload(
                    source,
                    out,
                    key=key,
                    nonce=parsed["nonce"],
                    aad=aad,
                    length=parsed["payload_len"],
                    tag=tag,
                    cancel=cancel,
                )
            except _IncrementalCancelled:
                raise
            except backup_format.BackupFormatError:
                raise
            except Exception as exc:  # noqa: BLE001 - authentication failure
                raise _error("BACKUP_AUTH_FAILED", "备份密码或认证失败") from exc
        return

    with path.open("rb") as source, open(
        backup_fs.extended(target), "wb"
    ) as out:
        source.seek(_HEADER_LEN + parsed["meta_len"])
        remaining = parsed["payload_len"]
        while remaining:
            _check_cancel(cancel)
            chunk = source.read(min(_CHUNK, remaining))
            if not chunk:
                raise _error("BACKUP_TRUNCATED", "增量载荷提前结束")
            out.write(chunk)
            remaining -= len(chunk)


class _IncrementalCancelled(Exception):
    pass


def _copy_stream(source: Path, target: Path, *, cancel: threading.Event | None) -> None:
    os.makedirs(backup_fs.extended(target.parent), exist_ok=True)
    with open(backup_fs.extended(source), "rb") as src, open(
        backup_fs.extended(target), "wb"
    ) as out:
        while True:
            _check_cancel(cancel)
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())


def _zip_add_file(
    archive: zipfile.ZipFile,
    name: str,
    source: Path,
    *,
    cancel: threading.Event | None,
) -> None:
    info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = 0o600 << 16
    source_path = backup_fs.extended(source)
    info.file_size = os.stat(source_path).st_size
    with open(source_path, "rb") as handle, archive.open(info, "w") as target:
        while True:
            _check_cancel(cancel)
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            target.write(chunk)


def _zip_add_bytes(
    archive: zipfile.ZipFile,
    name: str,
    data: bytes,
) -> None:
    info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = 0o600 << 16
    info.file_size = len(data)
    with archive.open(info, "w") as target:
        target.write(data)


def _write_delta_container(
    output: Path,
    payload: Path,
    metadata: dict[str, Any],
    *,
    password: str | None,
    cancel: threading.Event | None,
) -> None:
    payload_path = backup_fs.extended(payload)
    payload_len = os.stat(payload_path).st_size
    if payload_len > backup_format.MAX_TOTAL_BYTES:
        raise _error("BACKUP_SIZE_INVALID", "增量载荷超过上限")
    meta = _metadata_bytes(metadata)
    if password is None:
        mode = backup_format.MODE_PLAINTEXT
        salt = b""
        nonce = b""
    else:
        if not isinstance(password, str) or not password:
            raise _error("BACKUP_PASSWORD_REQUIRED", "加密备份必须提供非空密码")
        mode = backup_format.MODE_PASSWORD
        salt = secrets.token_bytes(32)
        nonce = secrets.token_bytes(12)
    header = _encode_header(
        mode=mode,
        payload_len=payload_len,
        salt=salt,
        nonce=nonce,
        meta=meta,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(f"{output.name}.tmp-{secrets.token_hex(8)}")
    try:
        with temp.open("wb") as out, open(payload_path, "rb") as source:
            out.write(header)
            out.write(meta)
            if mode == backup_format.MODE_PLAINTEXT:
                while True:
                    _check_cancel(cancel)
                    chunk = source.read(_CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
            else:
                key = backup_format.derive_key(password or "", salt)
                tag = backup_format.encrypt_payload(
                    source,
                    out,
                    key=key,
                    nonce=nonce,
                    aad=header + meta,
                    length=payload_len,
                    cancel=cancel,
                )
                out.write(tag)
            out.flush()
            os.fsync(out.fileno())
        _check_cancel(cancel)
        os.replace(temp, output)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def inspect_incremental(path: str | Path) -> dict[str, Any] | None:
    """Return incremental metadata, or None for a normal full package."""
    candidate = Path(path)
    try:
        with candidate.open("rb") as handle:
            magic = handle.read(8)
    except OSError as exc:
        raise _error("BACKUP_READ_FAILED", "无法读取备份文件") from exc
    if magic != _MAGIC:
        # A normal Format 1 package (or any other file) is not incremental.
        return None
    parsed, metadata = _read_header_and_meta(candidate)
    result = {
        "kind": "incremental",
        "encrypted": parsed["mode"] == backup_format.MODE_PASSWORD,
        "mode": parsed["mode"],
        "parent_name": _safe_name(str(metadata.get("parent_name", ""))),
        "parent_identity": str(metadata.get("parent_identity", "")),
        "current_identity": str(metadata.get("current_identity", "")),
        "payload_bytes": parsed["payload_len"],
        "created_at": metadata.get("created_at"),
    }
    if not result["parent_identity"] or not result["current_identity"]:
        raise _error("BACKUP_HEADER_INVALID", "增量备份身份缺失")
    return result


def read_parent(path: str | Path, *, password: str | None = None) -> str:
    """Validate the incremental file/password and return its safe parent name."""
    candidate = Path(path)
    try:
        with candidate.open("rb") as handle:
            magic = handle.read(8)
    except OSError as exc:
        raise _error("BACKUP_READ_FAILED", "无法读取增量备份") from exc
    if magic != _MAGIC:
        raise _error("BACKUP_NOT_INCREMENTAL", "不是增量备份")
    parsed, metadata = _read_header_and_meta(candidate)
    name = _safe_name(str(metadata.get("parent_name", "")))
    if parsed["mode"] == backup_format.MODE_PASSWORD:
        # Authenticate without retaining plaintext in memory or on disk.
        key = backup_format.derive_key(password or "", parsed["salt"])
        with candidate.open("rb") as source:
            source.seek(_HEADER_LEN + parsed["meta_len"] + parsed["payload_len"])
            tag = source.read(backup_format.TAG_LEN)
            if len(tag) != backup_format.TAG_LEN:
                raise _error("BACKUP_TRUNCATED", "增量备份认证标签缺失")
            source.seek(_HEADER_LEN + parsed["meta_len"])
            meta = json.dumps(
                metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            try:
                backup_format.decrypt_payload(
                    source,
                    _NullWriter(),
                    key=key,
                    nonce=parsed["nonce"],
                    aad=parsed["header"] + meta,
                    length=parsed["payload_len"],
                    tag=tag,
                )
            except backup_format.BackupFormatError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise _error("BACKUP_AUTH_FAILED", "备份密码或认证失败") from exc
    return name


def _sqlite_page_size(path: Path) -> int:
    try:
        with open(backup_fs.extended(path), "rb") as handle:
            header = handle.read(100)
    except OSError as exc:
        raise _error("BACKUP_READ_FAILED", "无法读取数据库") from exc
    if len(header) < 100 or header[:16] != b"SQLite format 3\x00":
        return 0
    raw = int.from_bytes(header[16:18], "big")
    if raw == 1:
        return 65536
    if raw < 512 or raw > 32768 or raw & (raw - 1):
        return 0
    return raw


def _database_delta(parent, current) -> dict[str, Any]:
    # The descriptor names the original bytes in both manifests. A full
    # writer check may also have created a migrated working copy.
    parent_db = parent.source_database_path
    current_db = current.source_database_path
    after = current.manifest["database"]
    descriptor: dict[str, Any] = {
        "kind": "full",
        "before": {
            "bytes": int(parent.manifest["database"].get("bytes", 0)),
            "sha256": str(parent.manifest["database"].get("sha256", "")),
        },
        "after": {
            "bytes": int(after.get("bytes", 0)),
            "sha256": str(after.get("sha256", "")),
        },
        "page_size": 0,
        "after_pages": 0,
        "changed": [],
    }
    page_size = _sqlite_page_size(parent_db)
    current_page_size = _sqlite_page_size(current_db)
    parent_bytes = parent_db.stat().st_size
    current_bytes = current_db.stat().st_size
    if (
        page_size
        and page_size == current_page_size
        and parent_bytes % page_size == 0
        and current_bytes % page_size == 0
    ):
        before_pages = parent_bytes // page_size
        after_pages = current_bytes // page_size
        changed: list[dict[str, Any]] = []
        with parent_db.open("rb") as before, current_db.open("rb") as after_handle:
            for page_index in range(after_pages):
                before_page = before.read(page_size) if page_index < before_pages else b""
                after_page = after_handle.read(page_size)
                if after_page == before_page:
                    continue
                changed.append(
                    {
                        "page": page_index,
                        "sha256": hashlib.sha256(after_page).hexdigest(),
                        "bytes": len(after_page),
                    }
                )
        if len(changed) <= _DB_PAGE_DIFF_MAX:
            descriptor.update(
                {
                    "kind": "sqlite-pages",
                    "page_size": page_size,
                    "after_pages": after_pages,
                    "changed": changed,
                }
            )
    return descriptor


def _input_password(path: Path, password: str | None) -> str | None:
    header, _ = backup_format.read_header(path)
    return password if header.mode == backup_format.MODE_PASSWORD else None


def _verify_input(service, path: Path, password: str | None, cancel):
    """Borrow a layer in its original revision, including the resealed result."""
    return service._verify_source(
        path, password=_input_password(path, password), cancel=cancel
    )


@contextmanager
def _verified_for_write(service, path: Path, password: str | None, cancel):
    # Writing still requires full validation of both source snapshots.
    result = service.verify(path, password=_input_password(path, password), cancel=cancel)
    try:
        yield result
    finally:
        service.discard_verified(result)


def _resource_delta(
    before_manifest: dict[str, Any], after_manifest: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    parent_resources = {entry["path"]: entry for entry in before_manifest["resources"]}
    current_resources = {entry["path"]: entry for entry in after_manifest["resources"]}
    files: list[dict[str, Any]] = []
    for path, entry in current_resources.items():
        before = parent_resources.get(path)
        if before is None or (
            int(before.get("bytes", -1)) != int(entry.get("bytes", -2))
            or str(before.get("sha256", "")) != str(entry.get("sha256", ""))
        ):
            files.append(
                {
                    "path": path,
                    "bytes": int(entry.get("bytes", 0)),
                    "sha256": str(entry.get("sha256", "")),
                }
            )
    files.sort(key=lambda item: item["path"])
    return files, sorted(set(parent_resources) - set(current_resources))


def _delta_for(
    parent, current
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    files, deletions = _resource_delta(parent.manifest, current.manifest)
    manifest = {
        "parent_name": None,
        "parent_identity": _identity(parent.manifest),
        "current_identity": _identity(current.manifest),
        "database": {
            "bytes": int(current.manifest["database"].get("bytes", 0)),
            "sha256": str(current.manifest["database"].get("sha256", "")),
        },
        "database_delta": _database_delta(parent, current),
        "files": files,
        "deletions": deletions,
        "current_manifest": current.manifest,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    return files, deletions, manifest


def _append_database_delta(
    archive: zipfile.ZipFile,
    delta: dict[str, Any],
    current_db: Path,
    *,
    cancel,
) -> None:
    if delta["kind"] == "full":
        _zip_add_file(archive, _DB_NAME, current_db, cancel=cancel)
        return
    page_size = int(delta["page_size"])
    with current_db.open("rb") as source:
        for entry in delta["changed"]:
            page = int(entry["page"])
            source.seek(page * page_size)
            data = source.read(page_size)
            if len(data) != int(entry["bytes"]):
                raise _error("BACKUP_DELTA_INVALID", "数据库增量页截断")
            if hashlib.sha256(data).hexdigest() != str(entry["sha256"]):
                raise _error("BACKUP_DELTA_INVALID", "数据库增量页摘要不匹配")
            _zip_add_bytes(archive, f"{_DB_PAGES}/{page}", data)


def create_incremental(
    service,
    parent_full: str | Path,
    current_full: str | Path,
    output: str | Path,
    *,
    parent_name: str,
    password: str | None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """Write a delta from one verified full package to the next."""
    parent_path = Path(parent_full)
    current_path = Path(current_full)
    output_path = Path(output)
    safe_parent_name = _safe_name(parent_name)
    _check_cancel(cancel)
    if output_path.suffix.lower() != backup_format.EXTENSION:
        raise _error("BACKUP_EXTENSION_INVALID", "备份文件必须使用 .kgmbackup 扩展名")

    if cancel is None:
        cancel = threading.Event()
    with (
        _verified_for_write(service, parent_path, password, cancel) as parent,
        _verified_for_write(service, current_path, password, cancel) as current,
        backup_fs.PrivateWorkArea(service._snapshot_work_root(), "incremental") as work,
    ):
        if "ai_portable" in current.manifest and password is None:
            raise _error("AI_PORTABLE_PASSWORD_REQUIRED", "携带 AI 配置的备份必须加密")
        zip_path = work.path / "delta-payload.zip"
        fd = work.create_file(zip_path)
        os.close(fd)
        metadata = _delta_for(parent, current)[2]
        metadata["parent_name"] = safe_parent_name
        header_metadata = {
            "kind": "incremental",
            "parent_name": safe_parent_name,
            "parent_identity": metadata["parent_identity"],
            "current_identity": metadata["current_identity"],
            "created_at": metadata["created_at"],
            "files": len(metadata["files"]),
            "deletions": len(metadata["deletions"]),
        }
        metadata_json = json.dumps(
            metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        if len(metadata_json) > backup_format.MAX_MANIFEST_BYTES:
            raise _error("BACKUP_MANIFEST_TOO_LARGE", "增量清单超过上限")
        with zipfile.ZipFile(
            zip_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True
        ) as archive:
            _zip_add_bytes(archive, _DELTA_NAME, metadata_json)
            _append_database_delta(
                archive,
                metadata["database_delta"],
                current.source_database_path,
                cancel=cancel,
            )
            for entry in metadata["files"]:
                source = current.resources_root.joinpath(
                    *PurePosixPath(entry["path"]).parts
                )
                _zip_add_file(
                    archive,
                    f"resources/{entry['path']}",
                    source,
                    cancel=cancel,
                )
        _write_delta_container(
            output_path,
            zip_path,
            header_metadata,
            password=password,
            cancel=cancel,
        )
        return {
            "path": str(output_path),
            "size": output_path.stat().st_size,
            "sha256": backup_format.sha256_file(output_path, cancel=cancel),
            "parent_name": safe_parent_name,
            "parent_identity": metadata["parent_identity"],
            "current_identity": metadata["current_identity"],
            "created_at": metadata["created_at"],
            "files": len(metadata["files"]),
            "deletions": len(metadata["deletions"]),
        }


def _read_delta_zip(zip_path: Path) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(backup_fs.extended(zip_path), "r") as archive:
            names = archive.namelist()
            if not names or names[0] != _DELTA_NAME:
                raise _error("BACKUP_DELTA_INVALID", "增量清单不是首个成员")
            if len(names) > backup_format.MAX_MEMBERS:
                raise _error("BACKUP_DELTA_INVALID", "增量成员数量超过上限")
            if len(set(names)) != len(names):
                raise _error("BACKUP_DELTA_INVALID", "增量成员重复")
            expanded = sum(item.file_size for item in archive.infolist())
            if expanded > backup_format.MAX_EXPANDED_BYTES:
                raise _error("BACKUP_SIZE_INVALID", "增量展开超过上限")
            for name in names:
                _safe_member(name)
            info = archive.getinfo(_DELTA_NAME)
            if info.file_size > backup_format.MAX_MANIFEST_BYTES:
                raise _error("BACKUP_MANIFEST_TOO_LARGE", "增量清单超过上限")
            with archive.open(info, "r") as handle:
                raw = handle.read(backup_format.MAX_MANIFEST_BYTES + 1)
            if len(raw) > backup_format.MAX_MANIFEST_BYTES:
                raise _error("BACKUP_MANIFEST_TOO_LARGE", "增量清单超过上限")
            data = backup_validate.parse_manifest_json(raw)
    except backup_validate.BackupValidationError as exc:
        raise _error("BACKUP_DELTA_INVALID", "增量清单无法解析") from exc
    except zipfile.BadZipFile as exc:
        raise _error("BACKUP_DELTA_INVALID", "增量载荷不是有效 ZIP") from exc
    # Historical writers omit kind in the payload.
    if not isinstance(data, dict) or data.get("kind", "incremental") != "incremental":
        raise _error("BACKUP_DELTA_INVALID", "增量清单结构不合法")
    if data.keys() - {"kind"} != {
        "parent_name", "parent_identity", "current_identity", "created_at",
        "database", "database_delta", "files", "deletions", "current_manifest",
    }:
        raise _error("BACKUP_DELTA_INVALID", "增量清单字段不合法")
    if not isinstance(data["files"], list) or not isinstance(data["deletions"], list):
        raise _error("BACKUP_DELTA_INVALID", "增量清单字段不合法")
    delta = data["database_delta"]
    if (
        not isinstance(delta, dict)
        or set(delta) != {"kind", "before", "after", "changed", "page_size", "after_pages"}
        or delta["kind"] not in ("full", "sqlite-pages")
        or type(delta["page_size"]) is not int
        or type(delta["after_pages"]) is not int
        or not isinstance(delta["changed"], list)
        or any(
            not isinstance(item, dict) or set(item) != {"page", "bytes", "sha256"}
            or type(item["page"]) is not int or type(item["bytes"]) is not int
            for item in delta["changed"]
        )
        or any(
            not isinstance(item, dict) or type(item.get("bytes")) is not int
            for item in (data["database"], delta["before"], delta["after"], *data["files"])
        )
    ):
        raise _error("BACKUP_DELTA_INVALID", "增量数据库描述不合法")
    try:
        expected = {_DELTA_NAME}
        expected.update(f"resources/{item['path']}" for item in data["files"])
        if delta.get("kind") == "full":
            if delta["changed"] or delta.get("page_size") != 0 or delta.get("after_pages") != 0:
                raise _error("BACKUP_DELTA_INVALID", "整库段不能包含页差异")
            expected.add(_DB_NAME)
        else:
            expected.update(f"{_DB_PAGES}/{item['page']}" for item in delta["changed"])
    except (KeyError, TypeError) as exc:
        raise _error("BACKUP_DELTA_INVALID", "增量成员描述不合法") from exc
    if set(names) != expected:
        raise _error("BACKUP_DELTA_INVALID", "增量成员与清单不一致")
    return data


def _copy_parent_resources(parent, target_root: Path, cancel) -> None:
    for entry in parent.manifest.get("resources", []):
        member = _safe_member(str(entry["path"]))
        source = parent.resources_root.joinpath(*member.parts)
        target = target_root.joinpath(*member.parts)
        _copy_stream(source, target, cancel=cancel)


def _apply_delta_files(
    zip_path: Path,
    metadata: dict[str, Any],
    target_root: Path,
    cancel,
) -> None:
    expected = {str(item["path"]): item for item in metadata.get("files", [])}
    with zipfile.ZipFile(backup_fs.extended(zip_path), "r") as archive:
        names = set(archive.namelist())
        for path, entry in expected.items():
            name = f"resources/{path}"
            if name not in names:
                raise _error("BACKUP_DELTA_INVALID", "增量文件缺失")
            member = _safe_member(path)
            info = archive.getinfo(name)
            if info.file_size != int(entry.get("bytes", -1)):
                raise _error("BACKUP_DELTA_INVALID", "增量文件长度不匹配")
            target = target_root.joinpath(*member.parts)
            os.makedirs(backup_fs.extended(target.parent), exist_ok=True)
            digest = hashlib.sha256()
            with archive.open(info, "r") as source, open(
                backup_fs.extended(target), "wb"
            ) as out:
                while True:
                    _check_cancel(cancel)
                    chunk = source.read(_CHUNK)
                    if not chunk:
                        break
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != str(entry.get("sha256", "")):
                raise _error("BACKUP_DELTA_INVALID", "增量文件摘要不匹配")


def _validate_tree(
    manifest: dict[str, Any], db_path: Path, resources_root: Path, *, cancel=None
) -> None:
    database = manifest.get("database") if isinstance(manifest, dict) else None
    if not isinstance(database, dict):
        raise _error("BACKUP_DELTA_INVALID", "增量清单缺少数据库")
    db_path_extended = backup_fs.extended(db_path)
    if os.stat(db_path_extended).st_size != int(database.get("bytes", -1)):
        raise _error("BACKUP_DELTA_INVALID", "增量数据库长度不匹配")
    if backup_format.sha256_file(
        Path(db_path_extended), cancel=cancel
    ) != str(database.get("sha256", "")):
        raise _error("BACKUP_DELTA_INVALID", "增量数据库摘要不匹配")
    resources = manifest.get("resources")
    if not isinstance(resources, list):
        raise _error("BACKUP_DELTA_INVALID", "增量清单缺少资源")
    seen: set[str] = set()
    for entry in resources:
        if not isinstance(entry, dict):
            raise _error("BACKUP_DELTA_INVALID", "增量资源项不合法")
        path = str(entry.get("path", ""))
        member = _safe_member(path)
        if path in seen:
            raise _error("BACKUP_DELTA_INVALID", "增量资源重复")
        seen.add(path)
        target = resources_root.joinpath(*member.parts)
        target_extended = backup_fs.extended(target)
        if not os.path.isfile(target_extended):
            raise _error("BACKUP_DELTA_INVALID", "增量资源缺失")
        if os.stat(target_extended).st_size != int(entry.get("bytes", -1)):
            raise _error("BACKUP_DELTA_INVALID", "增量资源长度不匹配")
        if backup_format.sha256_file(
            Path(target_extended), cancel=cancel
        ) != str(entry.get("sha256", "")):
            raise _error("BACKUP_DELTA_INVALID", "增量资源摘要不匹配")


def _write_full_container(
    output: Path,
    manifest: dict[str, Any],
    db_path: Path,
    resources_root: Path,
    *,
    password: str | None,
    cancel,
) -> None:
    # The plaintext rebuild ZIP stays inside the private work area; only the
    # final container bytes (already encrypted when a password is set) are
    # written beside the chosen output.  Internal temp names stay short and
    # random instead of nesting output.name, so a deep output directory does
    # not multiply the chosen filename into a >MAX_PATH sibling path.
    temp_zip = db_path.parent / f"full-payload-{secrets.token_hex(8)}.zip"
    temp_out = output.parent / f".kgm-out-{secrets.token_hex(12)}.tmp"
    try:
        manifest_raw = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        if len(manifest_raw) > backup_format.MAX_MANIFEST_BYTES:
            raise _error("BACKUP_MANIFEST_TOO_LARGE", "清单超过上限")
        temp_zip_path = backup_fs.extended(temp_zip)
        with zipfile.ZipFile(
            temp_zip_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True
        ) as archive:
            _zip_add_bytes(archive, backup_format.MANIFEST_NAME, manifest_raw)
            _zip_add_file(archive, backup_format.DATABASE_NAME, db_path, cancel=cancel)
            for entry in manifest.get("resources", []):
                path = str(entry["path"])
                member = _safe_member(path)
                _zip_add_file(
                    archive,
                    path,
                    resources_root.joinpath(*member.parts),
                    cancel=cancel,
                )
        payload_size = os.stat(temp_zip_path).st_size
        if payload_size + backup_format.HEADER_LEN + (
            backup_format.TAG_LEN if password is not None else 0
        ) > backup_format.MAX_TOTAL_BYTES:
            raise _error("BACKUP_SIZE_INVALID", "恢复包超过上限")
        if password is None:
            mode = backup_format.MODE_PLAINTEXT
            salt = b""
            nonce = b""
        else:
            if not isinstance(password, str) or not password:
                raise _error("BACKUP_PASSWORD_REQUIRED", "加密备份必须提供非空密码")
            mode = backup_format.MODE_PASSWORD
            salt = secrets.token_bytes(backup_format.SALT_LEN)
            nonce = secrets.token_bytes(backup_format.NONCE_LEN)
        header = backup_format.encode_header(
            mode=mode, payload_len=payload_size, salt=salt, nonce=nonce
        )
        with temp_out.open("wb") as out, open(temp_zip_path, "rb") as source:
            out.write(header)
            if mode == backup_format.MODE_PLAINTEXT:
                while True:
                    _check_cancel(cancel)
                    chunk = source.read(_CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
            else:
                key = backup_format.derive_key(password or "", salt)
                tag = backup_format.encrypt_payload(
                    source,
                    out,
                    key=key,
                    nonce=nonce,
                    aad=header,
                    length=payload_size,
                    cancel=cancel,
                )
                out.write(tag)
            out.flush()
            os.fsync(out.fileno())
        _check_cancel(cancel)
        os.replace(temp_out, output)
    finally:
        for path, extended_path in (
            (temp_zip, backup_fs.extended(temp_zip)),
            (temp_out, None),
        ):
            try:
                if extended_path is not None:
                    os.unlink(extended_path)
                else:
                    path.unlink()
            except FileNotFoundError:
                pass


def _verified_pages(parent_db: Path, zip_path: Path, metadata: dict[str, Any], cancel):
    delta = metadata["database_delta"]
    if delta.get("kind") != "sqlite-pages":
        raise _error("BACKUP_DELTA_INVALID", "数据库增量类型不合法")
    page_size = delta.get("page_size")
    after_bytes = metadata["database"]["bytes"]
    after_pages = delta.get("after_pages")
    if (
        type(page_size) is not int
        or page_size <= 0
        or page_size != _sqlite_page_size(parent_db)
        or type(after_pages) is not int
        or after_pages * page_size != after_bytes
    ):
        raise _error("BACKUP_DELTA_INVALID", "数据库增量页参数不合法")
    changed = delta.get("changed", [])
    expected = {item["page"] for item in changed}
    if len(expected) != len(changed):
        raise _error("BACKUP_DELTA_INVALID", "数据库增量页重复")
    with zipfile.ZipFile(backup_fs.extended(zip_path), "r") as archive:
        names = set(archive.namelist())
        for entry in changed:
            _check_cancel(cancel)
            page = entry["page"]
            if page < 0 or page >= after_pages:
                raise _error("BACKUP_DELTA_INVALID", "数据库增量页越界")
            name = f"{_DB_PAGES}/{page}"
            if name not in names:
                raise _error("BACKUP_DELTA_INVALID", "数据库增量页缺失")
            info = archive.getinfo(name)
            if info.file_size != page_size or entry["bytes"] != page_size:
                raise _error("BACKUP_DELTA_INVALID", "数据库增量页长度不匹配")
            data = archive.read(info)
            if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
                raise _error("BACKUP_DELTA_INVALID", "数据库增量页摘要不匹配")
            yield page, data


def _reconstruction_parent(parent, zip_path: Path, metadata: dict[str, Any], work, cancel) -> Path:
    """Select the baseline before applying any pages. Never retry a failed layer."""
    original = parent.source_database_path
    manifest = metadata["current_manifest"]
    delta = metadata["database_delta"]
    # This writer compared the upgraded verification copy with the new
    # snapshot, but recorded the *original* parent's identity and digest.
    # The target is pinned to the exact historical 0030 revision, never read
    # from an arbitrary remote/newer revision; current head only needs to be
    # able to reconstruct that historical target before normal endpoint
    # verification/upgrade to the current head.
    if (
        delta.get("kind") != "sqlite-pages"
        or parent.source_revision != _LEGACY_SOURCE_REVISION
        or manifest["database_revision"] != _LEGACY_TARGET_REVISION
        or parent.manifest["source_identity"].get("commit") != _LEGACY_O_COMMIT
        or manifest["source_identity"].get("commit") != _LEGACY_V_COMMIT
        or delta.get("page_size") != _PAGE_SIZE_DEFAULT
        or metadata["database"]["bytes"] <= parent.source_bytes
    ):
        return original

    # A raw diff necessarily includes every page beyond the original EOF.
    # Validate all entries and their bytes before opening a migration copy.
    first_new = parent.source_bytes // delta["page_size"]
    added = sum(
        page >= first_new for page, _ in _verified_pages(original, zip_path, metadata, cancel)
    )
    if added == delta["after_pages"] - first_new:
        return original

    _check_cancel(cancel)
    baseline = work.subdir("legacy") / "baseline.db"
    os.close(work.create_file(baseline))
    _copy_stream(original, baseline, cancel=cancel)
    facts = backup_validate.validate_database(
        baseline,
        migrate_old=True,
        scratch_dir=work.subdir("legacy-schema"),
        target_revision=_LEGACY_TARGET_REVISION,
    )
    _check_cancel(cancel)
    if (
        facts["source_revision"] != parent.source_revision
        or facts["source_bytes"] != parent.source_bytes
        or facts["source_sha256"] != parent.source_sha256
        or facts["revision"] != _LEGACY_TARGET_REVISION
        or facts["revision"] != manifest["database_revision"]
        or facts["head_revision"] != backup_validate.head_revision()
    ):
        raise _error("BACKUP_PARENT_MISMATCH", "旧版增量基线与原始父包不一致")
    return baseline


def _materialize_database(
    parent_db: Path,
    zip_path: Path,
    metadata: dict[str, Any],
    target: Path,
    *,
    cancel,
) -> None:
    delta = metadata["database_delta"]
    if delta.get("kind") == "full":
        with zipfile.ZipFile(backup_fs.extended(zip_path), "r") as archive:
            if _DB_NAME not in archive.namelist():
                raise _error("BACKUP_DELTA_INVALID", "增量缺少数据库")
            info = archive.getinfo(_DB_NAME)
            if info.file_size != metadata["database"]["bytes"]:
                raise _error("BACKUP_DELTA_INVALID", "增量整库长度不匹配")
            with archive.open(info, "r") as source, open(
                backup_fs.extended(target), "wb"
            ) as out:
                while True:
                    _check_cancel(cancel)
                    chunk = source.read(_CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
        return

    _copy_stream(parent_db, target, cancel=cancel)
    page_size = delta.get("page_size")
    after_bytes = metadata["database"]["bytes"]
    with open(backup_fs.extended(target), "r+b") as out:
        for page, data in _verified_pages(parent_db, zip_path, metadata, cancel):
            out.seek(page * page_size)
            out.write(data)
        out.truncate(after_bytes)
        out.flush()
        os.fsync(out.fileno())
    if _sqlite_page_size(target) != page_size:
        raise _error("BACKUP_DELTA_INVALID", "增量目标页大小不匹配")


def _validate_layer(
    parent, header: dict[str, Any], metadata: dict[str, Any]
) -> dict[str, Any]:
    for key in ("parent_name", "parent_identity", "current_identity", "created_at"):
        if metadata.get(key) != header.get(key):
            raise _error("BACKUP_DELTA_INVALID", "增量头与清单不一致")
    if _identity(parent.manifest) != metadata["parent_identity"]:
        raise _error("BACKUP_PARENT_MISMATCH", "前序完整包与增量基线不一致")

    manifest = backup_validate._validate_manifest_schema(metadata["current_manifest"])
    if _identity(manifest) != metadata["current_identity"]:
        raise _error("BACKUP_DELTA_INVALID", "增量当前清单身份不一致")
    delta = metadata["database_delta"]
    before = {"bytes": parent.source_bytes, "sha256": parent.source_sha256}
    after = {key: manifest["database"][key] for key in ("bytes", "sha256")}
    if (
        delta.get("before") != before
        or delta.get("after") != after
        or metadata["database"] != after
    ):
        raise _error("BACKUP_DELTA_INVALID", "增量数据库描述与前后清单不一致")
    files, deletions = _resource_delta(parent.manifest, manifest)
    if (
        metadata["files"] != files
        or metadata["deletions"] != deletions
        or header.get("files") != len(files)
        or header.get("deletions") != len(deletions)
    ):
        raise _error("BACKUP_DELTA_INVALID", "增量资源变化与前后清单不一致")
    return manifest


def materialize_incremental(
    service,
    parent_full: str | Path,
    delta: str | Path,
    output: str | Path,
    *,
    password: str | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """Rebuild a normal full package from a verified parent plus a delta."""
    parent_path = Path(parent_full)
    delta_path = Path(delta)
    output_path = Path(output)
    _check_cancel(cancel)
    if output_path.suffix.lower() != backup_format.EXTENSION:
        raise _error("BACKUP_EXTENSION_INVALID", "备份文件必须使用 .kgmbackup 扩展名")
    inspect = inspect_incremental(delta_path)
    if inspect is None:
        raise _error("BACKUP_NOT_INCREMENTAL", "不是增量备份")
    parsed, header_meta = _read_header_and_meta(delta_path)
    if cancel is None:
        cancel = threading.Event()
    if os.path.lexists(output_path):
        raise _error("BACKUP_TARGET_EXISTS", "重建目标已存在")
    # Internal staging stays beside the chosen output but with a short random
    # name, independent of the user's output filename.  The final handoff is
    # still no-replace, and the verified package keeps the requested name.
    staged_output = output_path.with_name(
        f".kgm-build-{secrets.token_hex(12)}.tmp"
    )
    try:
        with backup_fs.PrivateWorkArea(service._snapshot_work_root(), "materialize") as work:
            zip_path = work.path / "delta.zip"
            os.close(work.create_file(zip_path))
            _decrypt_to_zip(
                delta_path,
                parsed,
                header_meta,
                password=password,
                target=zip_path,
                cancel=cancel,
            )
            metadata = _read_delta_zip(zip_path)
            with _verify_input(service, parent_path, password, cancel) as parent:
                manifest = _validate_layer(parent, header_meta, metadata)
                if "ai_portable" in manifest and not inspect["encrypted"]:
                    raise _error("BACKUP_PASSWORD_REQUIRED", "携带 AI 配置的增量必须加密")
                resources_root = work.subdir("resources")
                _copy_parent_resources(parent, resources_root, cancel)
                for path in metadata["deletions"]:
                    _check_cancel(cancel)
                    os.unlink(
                        backup_fs.extended(
                            resources_root.joinpath(*_safe_member(path).parts)
                        )
                    )
                _apply_delta_files(zip_path, metadata, resources_root, cancel)
                db_path = work.path / "kindergarten.db"
                os.close(work.create_file(db_path))
                baseline = _reconstruction_parent(parent, zip_path, metadata, work, cancel)
                _materialize_database(baseline, zip_path, metadata, db_path, cancel=cancel)

            _validate_tree(manifest, db_path, resources_root, cancel=cancel)
            _write_full_container(
                staged_output,
                manifest,
                db_path,
                resources_root,
                password=password,
                cancel=cancel,
            )
            # Re-open the actual container. Identity alone omits fields such
            # as the revision, AI section and resource roles.
            with _verify_input(service, staged_output, password, cancel) as rebuilt:
                header, _ = backup_format.read_header(staged_output)
                encrypted = header.mode == backup_format.MODE_PASSWORD
                if (
                    encrypted != (password is not None)
                    or rebuilt.manifest != manifest
                    or _identity(rebuilt.manifest) != metadata["current_identity"]
                ):
                    raise _error("BACKUP_DELTA_INVALID", "重建完整包清单不一致")
                digest = backup_format.sha256_file(staged_output, cancel=cancel)

        # Release both read leases before the atomic handoff.
        _check_cancel(cancel)
        backup_fs.publish_no_replace(staged_output, output_path)
    except BaseException as primary:
        try:
            staged_output.unlink(missing_ok=True)
        except OSError as cleanup:
            primary.add_note(f"rebuilt snapshot cleanup failed: {cleanup}")
        raise
    return {
        "path": str(output_path),
        "sha256": digest,
        "parent_identity": metadata["parent_identity"],
        "current_identity": metadata["current_identity"],
        "files": len(metadata["files"]),
        "deletions": len(metadata["deletions"]),
    }
