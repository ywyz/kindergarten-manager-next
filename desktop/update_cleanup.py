"""Bounded cleanup and read-only storage stats for managed update cache/backups.

Cleaning is deliberately conservative:

- U1 only removes the extraction tree it just verified, using that verified
  file list, never the ZIP and never a failed verification scene.
- Historical successful downloads are removed after signed metadata, ZIP and
  exact tree verification.  Strictly seven-day-old resolved failed staging and
  provable orphan cache follow narrower rules; unproved or abnormal records
  stay.  Tree proofs are saved before deleting signed ZIPs and download proofs
  can be saved per download id in dedicated updates directories.
- Only managed ``install_root/backups/<plan_id>`` copies with a matching older
  signed package tree proof are eligible, and only when a newer verified
  usable backup exists.  First-install/unproved/unknown/extra content stays.
- Sync APIs: ``scan_update_storage`` (read-only summary),
  ``cleanup_update_storage`` (bounded deletion) and compatibility
  ``cleanup_old_downloads``.  Summaries are path-free counts/bytes/busy/failed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

import update_identity
import update_install
import update_manifest
import update_paths
import update_process
from update_fs import (
    PathSafetyError,
    ensure_safe_path,
    has_multiple_hard_links,
    is_reparse_point,
)
from update_manifest import (
    MAX_PACKAGE_BYTES,
    MAX_PACKAGE_FILES,
    ManifestError,
    parse_signed_manifest,
    strict_json_loads,
)

_DOWNLOAD_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_PLAN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_PACKAGE_ROOT = "KindergartenManager"
_PACKAGE_ZIP = "package.zip"
_CLEANUP_LOCK = threading.Lock()
_STALE_SECONDS = 7 * 24 * 60 * 60
_TREE_PROOF_DIR_NAME = "tree-proofs"
_DOWNLOAD_PROOF_DIR_NAME = "download-proofs"
_TREE_PROOF_SCHEMA = 1
_DOWNLOAD_PROOF_SCHEMA = 1
_FAILURE_JSON_LIMIT = 64 * 1024
_PHASE_FILE_LIMIT = 64 * 1024
_IDENTITY_FILE_LIMIT = 16 * 1024
_PROOF_FILE_LIMIT = 8192
_DOWNLOAD_PROOF_FILE_LIMIT = update_manifest.MAX_METADATA_BYTES * 8
_KNOWN_PHASES = frozenset(
    {
        "helper_started",
        "old_process_exited",
        "data_released",
        "package_reverified",
        "old_app_backed_up",
        "old_app_restored",
        "new_app_moved",
        "new_process_started",
        "success",
        "unknown",
        "failed",
        "revoked",
        "authorization_revoked",
        "close_bound",
        "close_finalized",
    }
)
_TREE_PROOF_MANIFEST_KEYS = (
    "app_id",
    "channel",
    "version",
    "build_id",
    "platform",
    "arch",
    "package_format",
    "package_root",
    "executable",
    "package_size",
    "package_sha256",
    "database_revision",
)
_ACTUAL_IDENTITY_KEYS = (
    "app_id",
    "app_name",
    "channel",
    "version",
    "build_id",
    "package_format",
    "platform",
    "arch",
    "python",
    "database_revision",
)


def _same_path(left: Path, right: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(
            os.path.abspath(str(right))
        )
    except (OSError, TypeError, ValueError):
        return False


def _overlaps(left: Path, right: Path) -> bool:
    try:
        a = left.resolve(strict=False)
        b = right.resolve(strict=False)
    except OSError:
        return True
    return a == b or a in b.parents or b in a.parents


def _safe_regular_file(path: Path) -> bool:
    try:
        ensure_safe_path(path)
        if is_reparse_point(path) or path.is_symlink() or not path.is_file():
            return False
        if has_multiple_hard_links(path):
            return False
        return True
    except (OSError, PathSafetyError):
        return False


def _raise_walk_error(error: OSError) -> None:
    raise error


def _list_extracted_tree(root: Path) -> tuple[dict[str, Path], set[str]]:
    """Walk one extracted tree without following or accepting links/hardlinks."""
    ensure_safe_path(root)
    if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
        raise PathSafetyError("解压树根不是安全目录")
    files: dict[str, Path] = {}
    dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=_raise_walk_error, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            candidate = base / name
            if is_reparse_point(candidate) or candidate.is_symlink() or not candidate.is_dir():
                raise PathSafetyError("解压树含链接目录")
            dirs.add(candidate.relative_to(root).as_posix())
        for name in filenames:
            candidate = base / name
            if is_reparse_point(candidate) or candidate.is_symlink() or not candidate.is_file():
                raise PathSafetyError("解压树含链接文件")
            if has_multiple_hard_links(candidate):
                raise PathSafetyError("解压树含硬链接文件")
            files[candidate.relative_to(root).as_posix()] = candidate
    return files, dirs


def _expected_dirs(relative_files: Iterable[str]) -> set[str]:
    dirs: set[str] = set()
    for relative in relative_files:
        parent = PurePosixPath(relative).parent
        while parent.as_posix() not in ("", "."):
            dirs.add(parent.as_posix())
            parent = parent.parent
    return dirs


def _remove_tree_from_verified_list(
    root: Path,
    expected_files: Iterable[str],
) -> bool:
    """Remove one tree entry-by-entry after proving its exact file list."""
    try:
        expected = set()
        for relative in expected_files:
            if not isinstance(relative, str) or not relative or "\\" in relative:
                return False
            pure = PurePosixPath(relative)
            if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
                return False
            expected.add(pure.as_posix())
        if not expected:
            return False
        if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
            return False
        ensure_safe_path(root)
        actual_files, actual_dirs = _list_extracted_tree(root)
        if set(actual_files) != expected:
            return False
        expected_dirs = _expected_dirs(expected)
        if actual_dirs != expected_dirs:
            return False
        for relative in sorted(actual_files):
            path = actual_files[relative]
            if (
                is_reparse_point(path)
                or path.is_symlink()
                or not path.is_file()
                or has_multiple_hard_links(path)
            ):
                return False
            path.unlink()
        for relative in sorted(actual_dirs, key=lambda item: item.count("/"), reverse=True):
            directory = root / relative
            if is_reparse_point(directory) or directory.is_symlink() or not directory.is_dir():
                return False
            directory.rmdir()
        if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
            return False
        root.rmdir()
        return not root.exists() and not root.is_symlink()
    except Exception:  # noqa: BLE001 - cleanup failure is non-fatal
        return False


def cleanup_verified_extraction(
    verified_root: str | Path,
    staging_dir: str | Path,
    expected_files: Iterable[str],
) -> bool:
    """Remove only this U1 run's verified extraction copy; never the ZIP."""
    try:
        root = Path(os.path.abspath(str(verified_root)))
        staging = Path(os.path.abspath(str(staging_dir)))
        if root.name != _PACKAGE_ROOT or not _same_path(root.parent, staging):
            return False
        return _remove_tree_from_verified_list(root, expected_files)
    except Exception:  # noqa: BLE001 - cleanup must never block a verified update
        return False


def _safe_zip_name(name: str) -> PurePosixPath:
    safe = update_manifest._safe_zip_name(name)
    if not safe.parts or safe.parts[0] != _PACKAGE_ROOT:
        raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 顶层目录不匹配")
    return safe


def _expected_zip_tree(
    package_zip: Path,
    manifest: update_manifest.UpdateManifest,
) -> tuple[dict[str, tuple[int, str]], set[str]]:
    """Validate the ZIP shape and return exact files/dirs plus SHA-256 hashes."""
    try:
        archive = zipfile.ZipFile(package_zip)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ManifestError("UPDATE_PACKAGE_INVALID", "包不是有效 ZIP") from exc
    files: dict[str, tuple[int, str]] = {}
    with archive:
        infos = archive.infolist()
        if not infos or len(infos) > MAX_PACKAGE_FILES:
            raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 条目数量不合法")
        total = 0
        seen: set[str] = set()
        folded: set[str] = set()
        for info in infos:
            if info.flag_bits & 0x1:
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 含加密条目")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 压缩方式不支持")
            safe = _safe_zip_name(info.filename)
            text = safe.as_posix()
            if text in seen:
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 路径重复")
            seen.add(text)
            if text.casefold() in folded:
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 路径大小写冲突")
            folded.add(text.casefold())
            if info.is_dir():
                continue
            if update_manifest._is_symlink(info):
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 含符号链接")
            total += info.file_size
            if total > MAX_PACKAGE_BYTES:
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 解压后超过大小上限")
            if info.file_size > 1024 * 1024 and info.compress_size > 0:
                if info.file_size / info.compress_size > 1000:
                    raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 压缩比异常")
            relative_parts = safe.parts[1:]
            if not relative_parts:
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 文件路径不合法")
            relative = PurePosixPath(*relative_parts).as_posix()
            digest = hashlib.sha256()
            written = 0
            with archive.open(info) as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    written += len(chunk)
                    if written > info.file_size or written > MAX_PACKAGE_BYTES:
                        raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 条目大小不符")
            if written != info.file_size:
                raise ManifestError("UPDATE_PACKAGE_INVALID", "ZIP 条目提前结束")
            files[relative] = (info.file_size, digest.hexdigest())
    return files, _expected_dirs(files)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _now_utc(value: object = None) -> datetime | None:
    if value is None:
        return datetime.now(timezone.utc)
    try:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            parsed = update_install._bounded_record_time(value)
            if parsed is None:
                return None
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def _identity_dict(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    try:
        raw = value.as_dict() if callable(getattr(value, "as_dict", None)) else value
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(raw, dict):
        return None
    if set(raw) != set(_ACTUAL_IDENTITY_KEYS):
        return None
    if not all(isinstance(raw.get(key), str) and raw.get(key) for key in _ACTUAL_IDENTITY_KEYS):
        return None
    return {key: str(raw[key]) for key in _ACTUAL_IDENTITY_KEYS}


def _valid_history_identity(value: object) -> bool:
    actual = _identity_dict(value)
    if actual is None:
        return False
    if actual["app_id"] != "kindergarten-manager-next":
        return False
    if actual["app_name"] != "KindergartenManager":
        return False
    if actual["channel"] not in ("stable", "preview"):
        return False
    if actual["package_format"] != "pyinstaller-onedir-zip-v1":
        return False
    if actual["platform"] != "windows" or actual["arch"] != "x64":
        return False
    try:
        update_identity.version_key(actual["version"])
        if update_identity.is_preview_version(actual["version"]) != (
            actual["channel"] == "preview"
        ):
            return False
        if str(uuid.UUID(actual["build_id"])) != actual["build_id"].lower():
            return False
    except (ValueError, AttributeError):
        return False
    return bool(actual["database_revision"])


def _actual_installed_identity(install_root: Path) -> dict[str, str] | None:
    app = install_root / "app"
    identity_path = app / "_internal" / "build_identity.json"
    try:
        ensure_safe_path(app)
        if is_reparse_point(app) or app.is_symlink() or not app.is_dir():
            return None
        if not _safe_regular_file(identity_path):
            return None
        if identity_path.stat().st_size > _IDENTITY_FILE_LIMIT:
            return None
        raw = strict_json_loads(identity_path.read_bytes(), package=True)
    except Exception:  # noqa: BLE001
        return None
    actual = _identity_dict(raw)
    if actual is None or not _valid_history_identity(actual):
        return None
    return actual


def _walk_hashed_tree(
    root: Path,
) -> tuple[dict[str, tuple[int, str, Path]], set[str]]:
    """Hash a safe ordinary tree once; reject links, hardlinks and unknown nodes."""
    ensure_safe_path(root)
    if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
        raise PathSafetyError("树根不是安全目录")
    files: dict[str, tuple[int, str, Path]] = {}
    dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=_raise_walk_error, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            candidate = base / name
            if (
                is_reparse_point(candidate)
                or candidate.is_symlink()
                or not candidate.is_dir()
            ):
                raise PathSafetyError("树含链接目录")
            dirs.add(candidate.relative_to(root).as_posix())
        for name in filenames:
            candidate = base / name
            if (
                is_reparse_point(candidate)
                or candidate.is_symlink()
                or not candidate.is_file()
                or has_multiple_hard_links(candidate)
            ):
                raise PathSafetyError("树含链接或硬链接文件")
            size = candidate.stat().st_size
            files[candidate.relative_to(root).as_posix()] = (
                size,
                _sha256_file(candidate),
                candidate,
            )
    return files, dirs


def _tree_digest(
    files: dict[str, tuple[Any, ...]], dirs: Iterable[str]
) -> str:
    digest = hashlib.sha256()
    for relative in sorted(set(dirs)):
        digest.update(b"D\0" + relative.encode("utf-8") + b"\0")
    for relative in sorted(files):
        value = files[relative]
        size = int(value[0])
        file_hash = str(value[1])
        digest.update(
            b"F\0"
            + relative.encode("utf-8")
            + b"\0"
            + str(size).encode("ascii")
            + b"\0"
            + file_hash.encode("ascii")
            + b"\0"
        )
    return digest.hexdigest()


def _tree_latest_mtime(root: Path) -> float | None:
    """Latest safe mtime/ctime? Only ordinary file/dir mtimes; never follow links."""
    latest: float | None = None
    try:
        ensure_safe_path(root)
        if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
            return None
        root_stat = root.stat()
        latest = float(root_stat.st_mtime)
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=_raise_walk_error, followlinks=False):
            base = Path(dirpath)
            for name in list(dirnames):
                candidate = base / name
                if (
                    is_reparse_point(candidate)
                    or candidate.is_symlink()
                    or not candidate.is_dir()
                ):
                    return None
                latest = max(latest, float(candidate.stat().st_mtime))
            for name in filenames:
                candidate = base / name
                if (
                    is_reparse_point(candidate)
                    or candidate.is_symlink()
                    or not candidate.is_file()
                ):
                    return None
                latest = max(latest, float(candidate.stat().st_mtime))
        return latest
    except (OSError, PathSafetyError):
        return None


def _occupancy(path: Path) -> tuple[int, bool]:
    """Safe bounded byte occupancy; never follows or counts links."""
    total = 0
    safe = True
    try:
        ensure_safe_path(path)
        if is_reparse_point(path) or path.is_symlink():
            return 0, False
        if path.is_file():
            if has_multiple_hard_links(path):
                return 0, False
            return max(0, path.stat().st_size), True
        if not path.is_dir():
            return 0, False
        for dirpath, dirnames, filenames in os.walk(path, topdown=True, onerror=_raise_walk_error, followlinks=False):
            base = Path(dirpath)
            for name in list(dirnames):
                candidate = base / name
                try:
                    bad = (
                        is_reparse_point(candidate)
                        or candidate.is_symlink()
                        or not candidate.is_dir()
                    )
                except (OSError, PathSafetyError):
                    bad = True
                if bad:
                    safe = False
                    if name in dirnames:
                        dirnames.remove(name)
            for name in filenames:
                candidate = base / name
                try:
                    if (
                        is_reparse_point(candidate)
                        or candidate.is_symlink()
                        or not candidate.is_file()
                    ):
                        safe = False
                        continue
                    if has_multiple_hard_links(candidate):
                        safe = False
                        continue
                    total += max(0, candidate.stat().st_size)
                except (OSError, PathSafetyError):
                    safe = False
        return total, safe
    except (OSError, PathSafetyError):
        return 0, False


def _verify_plan_manifest(
    plan: update_install.InstallPlan,
    source: Any,
) -> update_manifest.UpdateManifest | None:
    try:
        target = plan.target
        current = plan.current
        if not isinstance(target, dict) or not isinstance(current, dict):
            return None
        channel = target.get("channel")
        if channel not in ("stable", "preview"):
            return None
        current_version = current.get("version")
        current_revision = current.get("database_revision")
        if not isinstance(current_version, str) or not isinstance(current_revision, str):
            return None
        if source is None or not getattr(source, "public_keys", None):
            return None
        if getattr(source, "provider", "fixed") == "github":
            effective = replace(source, channel=channel)
        else:
            if getattr(source, "channel", None) != channel:
                return None
            effective = source
        metadata_path = Path(plan.metadata_path)
        if not _same_path(metadata_path, Path(plan.state_dir) / "update_metadata.json"):
            return None
        if not _safe_regular_file(metadata_path):
            return None
        raw_document = strict_json_loads(metadata_path.read_bytes(), package=True)
        if (
            not isinstance(raw_document, dict)
            or set(raw_document) != {"raw"}
            or not isinstance(raw_document.get("raw"), str)
        ):
            return None
        metadata_raw = raw_document["raw"].encode("utf-8")
        manifest = parse_signed_manifest(
            metadata_raw,
            effective,
            current_version,
            current_revision,
        )
        for key, value in (
            ("app_id", manifest.app_id),
            ("channel", manifest.channel),
            ("version", manifest.version),
            ("build_id", manifest.build_id),
            ("platform", manifest.platform),
            ("arch", manifest.arch),
            ("package_format", manifest.package_format),
            ("package_root", manifest.package_root),
            ("executable", manifest.executable),
            ("package_size", manifest.package_size),
            ("package_sha256", manifest.package_sha256),
            ("database_revision", manifest.database_revision),
        ):
            if target.get(key) != value:
                return None
        return manifest
    except Exception:  # noqa: BLE001 - unverifiable history is kept
        return None


def _plan_manifest(
    ctx: _CleanupContext, plan: update_install.InstallPlan
) -> update_manifest.UpdateManifest | None:
    key = plan.plan_id
    if key not in ctx.plan_manifests:
        ctx.plan_manifests[key] = _verify_plan_manifest(plan, ctx.source)
    return ctx.plan_manifests[key]


def _verify_signed_metadata_raw(
    raw: object, source: Any
) -> update_manifest.UpdateManifest | None:
    """Verify signed metadata bytes independently of the current app version."""
    try:
        if not isinstance(raw, (bytes, bytearray)):
            return None
        if not raw or len(raw) > update_manifest.MAX_METADATA_BYTES:
            return None
        if source is None or not getattr(source, "public_keys", None):
            return None
        envelope = strict_json_loads(bytes(raw), package=True)
        if not isinstance(envelope, dict):
            return None
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return None
        channel = payload.get("channel")
        if channel not in ("stable", "preview"):
            return None
        supported = payload.get("supported_source_revisions")
        if (
            not isinstance(supported, list)
            or not supported
            or not isinstance(supported[0], str)
            or not supported[0]
        ):
            return None
        if getattr(source, "provider", "fixed") == "github":
            effective = replace(source, channel=channel)
        else:
            effective = source
        return parse_signed_manifest(
            bytes(raw), effective, "0.0.0", supported[0]
        )
    except Exception:  # noqa: BLE001
        return None


def _ensure_safe_directory(path: Path) -> bool:
    try:
        ensure_safe_path(path)
        if path.exists() or path.is_symlink():
            if (
                is_reparse_point(path)
                or path.is_symlink()
                or not path.is_dir()
            ):
                return False
            return True
        path.mkdir(parents=True, exist_ok=True)
        ensure_safe_path(path)
        return (
            path.exists()
            and not path.is_symlink()
            and not is_reparse_point(path)
            and path.is_dir()
        )
    except (OSError, PathSafetyError):
        return False


def _write_proof_json_exclusive(path: Path, document: dict[str, Any]) -> bool:
    """Create one new proof file and never overwrite an existing path."""
    created = False
    fd = None
    try:
        ensure_safe_path(path)
        if os.path.lexists(path):
            return False
        if not _ensure_safe_directory(path.parent):
            return False
        ensure_safe_path(path)
        data = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(str(path), flags, 0o600)
        created = True
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except FileExistsError:
        return False
    except Exception:  # noqa: BLE001
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if created:
            try:
                path.unlink()
            except OSError:
                pass
        return False


def _tree_proof_dir(install_root: Path) -> Path:
    return (
        install_root
        / update_paths.UPDATES_DIR_NAME
        / _TREE_PROOF_DIR_NAME
    )


def _download_proof_dir(install_root: Path) -> Path:
    return (
        install_root
        / update_paths.UPDATES_DIR_NAME
        / _DOWNLOAD_PROOF_DIR_NAME
    )


def _manifest_proof_binding(manifest: update_manifest.UpdateManifest) -> dict[str, Any]:
    return {
        "app_id": manifest.app_id,
        "channel": manifest.channel,
        "version": manifest.version,
        "build_id": manifest.build_id,
        "platform": manifest.platform,
        "arch": manifest.arch,
        "package_format": manifest.package_format,
        "package_root": manifest.package_root,
        "executable": manifest.executable,
        "package_size": manifest.package_size,
        "package_sha256": manifest.package_sha256,
        "database_revision": manifest.database_revision,
    }


def _proof_hex(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _read_tree_proof(
    install_root: Path, manifest: update_manifest.UpdateManifest
) -> dict[str, Any] | None:
    try:
        path = _tree_proof_dir(install_root) / f"{manifest.package_sha256}.json"
        ensure_safe_path(path)
        if not _safe_regular_file(path):
            return None
        if path.stat().st_size > _PROOF_FILE_LIMIT:
            return None
        data = strict_json_loads(path.read_bytes(), package=True)
        expected_keys = {
            "schema_version",
            "package_sha256",
            "package_size",
            "tree_sha256",
            "file_count",
            "dir_count",
            "total_bytes",
            "manifest",
        }
        if (
            not isinstance(data, dict)
            or set(data) != expected_keys
            or not isinstance(data.get("schema_version"), int)
            or isinstance(data.get("schema_version"), bool)
            or data.get("schema_version") != _TREE_PROOF_SCHEMA
            or data.get("package_sha256") != manifest.package_sha256
            or data.get("package_size") != manifest.package_size
            or not _proof_hex(data.get("tree_sha256"))
            or not isinstance(data.get("file_count"), int)
            or isinstance(data.get("file_count"), bool)
            or data.get("file_count") < 0
            or not isinstance(data.get("dir_count"), int)
            or isinstance(data.get("dir_count"), bool)
            or data.get("dir_count") < 0
            or not isinstance(data.get("total_bytes"), int)
            or isinstance(data.get("total_bytes"), bool)
            or data.get("total_bytes") < 0
            or not isinstance(data.get("manifest"), dict)
            or data.get("manifest") != _manifest_proof_binding(manifest)
        ):
            return None
        return data
    except Exception:  # noqa: BLE001
        return None


def _write_tree_proof(
    install_root: Path,
    manifest: update_manifest.UpdateManifest,
    files: dict[str, tuple[Any, ...]],
    dirs: Iterable[str],
) -> bool:
    try:
        dir_set = set(dirs)
        document = {
            "schema_version": _TREE_PROOF_SCHEMA,
            "package_sha256": manifest.package_sha256,
            "package_size": manifest.package_size,
            "tree_sha256": _tree_digest(files, dir_set),
            "file_count": len(files),
            "dir_count": len(dir_set),
            "total_bytes": sum(int(value[0]) for value in files.values()),
            "manifest": _manifest_proof_binding(manifest),
        }
        directory = _tree_proof_dir(install_root)
        path = directory / f"{manifest.package_sha256}.json"
        if path.exists() or path.is_symlink():
            existing = _read_tree_proof(install_root, manifest)
            return existing is not None and existing.get(
                "tree_sha256"
            ) == document["tree_sha256"] and existing.get(
                "file_count"
            ) == document["file_count"] and existing.get(
                "dir_count"
            ) == document["dir_count"] and existing.get(
                "total_bytes"
            ) == document["total_bytes"]
        ensure_safe_path(install_root)
        if not _write_proof_json_exclusive(path, document):
            return False
        return _read_tree_proof(install_root, manifest) is not None
    except Exception:  # noqa: BLE001
        return False


def _read_download_proof(
    install_root: Path, download_id: str, source: Any
) -> update_manifest.UpdateManifest | None:
    try:
        if not _DOWNLOAD_ID_RE.fullmatch(download_id):
            return None
        path = _download_proof_dir(install_root) / f"{download_id}.json"
        ensure_safe_path(path)
        if not _safe_regular_file(path):
            return None
        if path.stat().st_size > _DOWNLOAD_PROOF_FILE_LIMIT:
            return None
        data = strict_json_loads(path.read_bytes(), package=True)
        if (
            not isinstance(data, dict)
            or set(data) != {"schema_version", "raw"}
            or not isinstance(data.get("schema_version"), int)
            or isinstance(data.get("schema_version"), bool)
            or data.get("schema_version") != _DOWNLOAD_PROOF_SCHEMA
            or not isinstance(data.get("raw"), str)
            or not data.get("raw")
        ):
            return None
        return _verify_signed_metadata_raw(data["raw"].encode("utf-8"), source)
    except Exception:  # noqa: BLE001
        return None


def save_verified_download_proof(
    install_root: str | Path,
    download_id: str,
    metadata_raw: bytes,
    source: Any,
) -> bool:
    """Save one small U1 signed-metadata credential keyed by download id."""
    try:
        if not isinstance(download_id, str) or not _DOWNLOAD_ID_RE.fullmatch(
            download_id
        ):
            return False
        if isinstance(metadata_raw, str):
            metadata_bytes = metadata_raw.encode("utf-8")
        elif isinstance(metadata_raw, (bytes, bytearray)):
            metadata_bytes = bytes(metadata_raw)
        else:
            return False
        if not metadata_bytes:
            return False
        manifest = _verify_signed_metadata_raw(metadata_bytes, source)
        if manifest is None:
            return False
        install = Path(os.path.abspath(str(install_root)))
        ensure_safe_path(install)
        if (
            is_reparse_point(install)
            or install.is_symlink()
            or not install.is_dir()
        ):
            return False
        directory = _download_proof_dir(install)
        path = directory / f"{download_id}.json"
        if path.exists() or path.is_symlink():
            existing = _read_download_proof(install, download_id, source)
            if existing is None:
                return False
            existing_path = _download_proof_dir(install) / f"{download_id}.json"
            if not _safe_regular_file(existing_path):
                return False
            try:
                existing_doc = strict_json_loads(
                    existing_path.read_bytes(), package=True
                )
            except Exception:  # noqa: BLE001
                return False
            return (
                isinstance(existing_doc, dict)
                and existing_doc.get("raw")
                == metadata_bytes.decode("utf-8")
            )
        if not _ensure_safe_directory(directory):
            return False
        ensure_safe_path(path)
        if not _write_proof_json_exclusive(
            path,
            {
                "schema_version": _DOWNLOAD_PROOF_SCHEMA,
                "raw": metadata_bytes.decode("utf-8"),
            },
        ):
            return False
        return _read_download_proof(install, download_id, source) is not None
    except Exception:  # noqa: BLE001
        return False


def _plan_references_candidate(plan: update_install.InstallPlan, candidate: Path) -> bool:
    for value in (plan.staging_dir, plan.package_zip):
        try:
            if _overlaps(candidate, Path(value)):
                return True
        except (OSError, TypeError, ValueError):
            return True
    return False


def _plan_protected_paths_overlap(
    plan: update_install.InstallPlan, candidate: Path
) -> bool:
    values = [
        plan.data_dir,
        plan.credential_root,
        plan.install_app_dir,
        plan.backup_dir,
        plan.state_dir,
        plan.metadata_path,
        plan.helper_path,
        plan.new_app_path,
    ]
    if getattr(plan, "release_config", ""):
        values.append(plan.release_config)
    for value in values:
        try:
            if _overlaps(candidate, Path(value)):
                return True
        except (OSError, TypeError, ValueError):
            return True
    return False


def _read_safe_phase_names(state_dir: Path) -> tuple[bool, set[str]]:
    directory = state_dir / "phases"
    names: set[str] = set()
    try:
        if not os.path.lexists(directory):
            return True, names
        if not _safe_directory(directory):
            return False, set()
        ensure_safe_path(directory)
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except (OSError, PathSafetyError, ValueError):
        return False, set()
    for entry in entries:
        if not entry.name.endswith(".json"):
            continue
        try:
            if not _safe_regular_file(entry):
                return False, set()
            if entry.stat().st_size > _PHASE_FILE_LIMIT:
                return False, set()
            value = strict_json_loads(entry.read_bytes(), package=True)
        except Exception:  # noqa: BLE001
            return False, set()
        if not isinstance(value, dict) or not isinstance(value.get("phase"), str):
            return False, set()
        names.add(value["phase"])
    return True, names


def _scan_history(install_root: Path) -> tuple[list[dict[str, Any]], bool]:
    """Load all install-state records; invalid/unknown history disables cleanup."""
    state_root = install_root / "install-state"
    records: list[dict[str, Any]] = []
    if not os.path.lexists(state_root):
        return records, True
    if not _safe_directory(state_root):
        return records, False
    try:
        ensure_safe_path(state_root)
        states = sorted(state_root.iterdir(), key=lambda item: item.name)
    except (OSError, PathSafetyError):
        return records, False
    for state in states:
        try:
            if is_reparse_point(state) or state.is_symlink() or not state.is_dir():
                return records, False
            ensure_safe_path(state)
            plan_path = state / "install-plan.json"
            if not _safe_regular_file(plan_path):
                return records, False
            plan = update_install.load_plan(plan_path)
        except (OSError, PathSafetyError, update_install.InstallPlanError):
            return records, False
        if (
            not _PLAN_ID_RE.fullmatch(plan.plan_id)
            or state.name != plan.plan_id
            or not _same_path(Path(plan.state_dir), state)
            or not _same_path(plan.plan_path, plan_path)
            or not _same_path(Path(plan.install_root), install_root)
            or not _same_path(Path(plan.install_app_dir), install_root / "app")
            or not _same_path(
                Path(plan.metadata_path), state / "update_metadata.json"
            )
            or not isinstance(plan.target, dict)
            or not isinstance(plan.current, dict)
        ):
            return records, False
        metadata_path = state / "update_metadata.json"
        if os.path.lexists(metadata_path) and not _safe_regular_file(metadata_path):
            return records, False
        helper_path = state / "helper-process.json"
        if os.path.lexists(helper_path):
            if not _safe_regular_file(helper_path):
                return records, False
            try:
                helper_raw = strict_json_loads(helper_path.read_bytes(), package=True)
                helper = update_process.identity_from_dict(helper_raw)
            except (OSError, ManifestError):
                return records, False
            if helper is None:
                return records, False
            try:
                if update_process.process_matches(helper):
                    return records, False
            except Exception:  # noqa: BLE001 - live/unknown helper blocks cleanup
                return records, False
        result: dict[str, Any] | None = None
        result_path = state / "install-result.json"
        if os.path.lexists(result_path):
            if not _safe_regular_file(result_path):
                return records, False
            try:
                result = strict_json_loads(result_path.read_bytes(), package=True)
            except (OSError, ManifestError):
                return records, False
            if not isinstance(result, dict) or (
                result.get("schema_version") != update_install.RESULT_SCHEMA
                or result.get("plan_id") != plan.plan_id
                or result.get("nonce") != plan.nonce
            ):
                return records, False
            if result.get("status") not in ("success", "failed", "unknown", "revoked"):
                return records, False
            if update_install._bounded_record_time(result.get("updated_at")) is None:
                return records, False
            if result.get("status") == "success":
                if not update_install.valid_success_receipt(plan, result):
                    return records, False
        phases_ok, phase_names = _read_safe_phase_names(state)
        if not phases_ok:
            return records, False
        records.append(
            {
                "plan": plan,
                "result": result,
                "status": result.get("status") if result else None,
                "phase_names": frozenset(phase_names),
            }
        )
    return records, True


class _CleanupContext:
    def __init__(
        self,
        *,
        install_root: Path,
        staging_root: Path,
        source: Any,
        data_dir: Path | None,
        credential_root: Path | None,
        protected_paths: tuple[Path, ...],
        current_identity: object,
        current_download_id: str | None,
        current_download_metadata_raw: object,
        now: datetime,
        cleanup_mode: bool,
    ):
        self.install_root = install_root
        self.staging_root = staging_root
        self.backups_root = install_root / "backups"
        self.source = source
        self.data_dir = data_dir
        self.credential_root = credential_root
        self.protected_paths = protected_paths
        self.current_identity = _identity_dict(current_identity)
        self.current_download_id = current_download_id
        self.cleanup_mode = cleanup_mode
        self.now = now
        self.failed = False
        self.busy = False
        self.expected_zip_cache: dict[tuple[str, int], tuple[dict, set]] = {}
        self.tree_proof_cache: dict[str, dict[str, Any] | None] = {}
        self.manifests_by_sha: dict[str, update_manifest.UpdateManifest] | None = None
        self.plan_manifests: dict[str, update_manifest.UpdateManifest | None] = {}
        self.current_manifest = None
        if current_download_metadata_raw is not None:
            raw = current_download_metadata_raw
            try:
                if isinstance(raw, str):
                    raw = raw.encode("utf-8")
                if isinstance(raw, (bytes, bytearray)):
                    self.current_manifest = _verify_signed_metadata_raw(
                        bytes(raw), source
                    )
            except Exception:  # noqa: BLE001
                self.current_manifest = None


def _metrics() -> dict[str, int]:
    return {
        "total_bytes": 0,
        "cleanable_bytes": 0,
        "cleaned_bytes": 0,
        "total_count": 0,
        "cleanable_count": 0,
        "cleaned_count": 0,
        "retained_count": 0,
    }


def _combine_metrics(cache: dict[str, int], backups: dict[str, int]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in _metrics():
        summary[key] = int(cache.get(key, 0)) + int(backups.get(key, 0))
    summary["cache"] = dict(cache)
    summary["backups"] = dict(backups)
    summary["busy"] = False
    summary["failed"] = False
    return summary


def _safe_directory(path: Path) -> bool:
    try:
        ensure_safe_path(path)
        if path.exists() or path.is_symlink():
            return (
                not path.is_symlink()
                and not is_reparse_point(path)
                and path.is_dir()
            )
        return False
    except (OSError, PathSafetyError):
        return False


def _safe_candidate_dir(candidate: Path, parent: Path) -> bool:
    try:
        if not _same_path(candidate.parent, parent):
            return False
        ensure_safe_path(candidate)
        return (
            candidate.exists()
            and not candidate.is_symlink()
            and not is_reparse_point(candidate)
            and candidate.is_dir()
        )
    except (OSError, PathSafetyError):
        return False


def _lock_busy(install_root: Path) -> bool:
    lock_path = install_root / ".update-install.lock"
    try:
        if not os.path.lexists(lock_path):
            return False
        ensure_safe_path(lock_path)
        if is_reparse_point(lock_path) or lock_path.is_symlink() or not lock_path.is_file():
            return True
        return not update_process.probe_file_not_occupied(lock_path)
    except Exception:  # noqa: BLE001
        return True


def _has_live_helper(install_root: Path) -> bool:
    state_root = install_root / "install-state"
    try:
        if not os.path.lexists(state_root):
            return False
        if not _safe_directory(state_root):
            return False
        ensure_safe_path(state_root)
        for state in state_root.iterdir():
            try:
                if is_reparse_point(state) or state.is_symlink() or not state.is_dir():
                    continue
                helper_path = state / "helper-process.json"
                if not os.path.lexists(helper_path):
                    continue
                if not _safe_regular_file(helper_path):
                    continue
                if helper_path.stat().st_size > _PHASE_FILE_LIMIT:
                    continue
                raw = strict_json_loads(helper_path.read_bytes(), package=True)
                helper = update_process.identity_from_dict(raw)
                if helper is not None and update_process.process_matches(helper):
                    return True
            except Exception:  # noqa: BLE001 - malformed history is failed, not busy
                continue
        return False
    except Exception:  # noqa: BLE001
        return False


def _scan_history_details(
    install_root: Path,
) -> tuple[list[dict[str, Any]], bool, bool]:
    records, ok = _scan_history(install_root)
    if ok:
        return records, True, False
    return records, False, _has_live_helper(install_root)


def _expected_tree_cached(
    ctx: _CleanupContext, zip_path: Path, manifest: update_manifest.UpdateManifest
) -> tuple[dict[str, tuple[int, str]], set[str]]:
    key = (manifest.package_sha256, manifest.package_size)
    cached = ctx.expected_zip_cache.get(key)
    if cached is not None:
        return cached
    files, dirs = _expected_zip_tree(zip_path, manifest)
    ctx.expected_zip_cache[key] = (files, dirs)
    return files, dirs


def _candidate_matches_manifest(
    ctx: _CleanupContext,
    candidate: Path,
    manifest: update_manifest.UpdateManifest,
    *,
    allow_failure_file: bool = False,
    known_zip_sha: str | None = None,
) -> dict[str, Any] | None:
    try:
        if not _safe_candidate_dir(candidate, candidate.parent):
            return None
        entries = {entry.name: entry for entry in candidate.iterdir()}
        allowed = {_PACKAGE_ZIP, manifest.package_root}
        if allow_failure_file:
            allowed.add("failure.json")
        if not set(entries) <= allowed:
            return None
        if any(
            is_reparse_point(entry) or entry.is_symlink()
            for entry in entries.values()
        ):
            return None
        zip_path = candidate / _PACKAGE_ZIP
        if not _safe_regular_file(zip_path):
            return None
        zip_stat = zip_path.stat()
        if zip_stat.st_size != manifest.package_size:
            return None
        zip_sha = (
            known_zip_sha
            if isinstance(known_zip_sha, str) and len(known_zip_sha) == 64
            else _sha256_file(zip_path)
        )
        if zip_sha != manifest.package_sha256:
            return None
        expected_files, expected_dirs = _expected_tree_cached(
            ctx, zip_path, manifest
        )
        actual_files = None
        actual_dirs = None
        root = candidate / manifest.package_root
        if root.exists() or root.is_symlink():
            if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
                return None
            actual_files, actual_dirs = _walk_hashed_tree(root)
            if set(actual_files) != set(expected_files) or actual_dirs != expected_dirs:
                return None
            for relative, (size, digest) in expected_files.items():
                value = actual_files.get(relative)
                if value is None or value[0] != size or value[1] != digest:
                    return None
        return {
            "expected_files": expected_files,
            "expected_dirs": expected_dirs,
            "actual_files": actual_files,
            "actual_dirs": actual_dirs,
            "zip_path": zip_path,
            "zip_stat": (int(zip_stat.st_size), int(zip_stat.st_mtime_ns)),
            "zip_sha": zip_sha,
        }
    except Exception:  # noqa: BLE001
        return None


def _failure_file_time(candidate: Path) -> tuple[bool, datetime | None]:
    try:
        path = candidate / "failure.json"
        if not _safe_regular_file(path):
            return False, None
        if path.stat().st_size > _FAILURE_JSON_LIMIT:
            return False, None
        data = strict_json_loads(path.read_bytes(), package=True)
        if (
            not isinstance(data, dict)
            or set(data) != {"code", "message", "utc"}
            or not all(
                isinstance(data.get(key), str) and data.get(key)
                for key in ("code", "message", "utc")
            )
            or len(data["code"]) > 80
            or len(data["message"]) > 4096
        ):
            return False, None
        parsed = update_install._bounded_record_time(data["utc"])
        if parsed is None:
            return False, None
        return True, parsed
    except Exception:  # noqa: BLE001
        return False, None


def _valid_failure_file(candidate: Path) -> bool:
    return _failure_file_time(candidate)[0]


def _is_stale(
    ctx: _CleanupContext,
    candidate: Path,
    extra_times: Iterable[datetime] = (),
) -> bool:
    latest = _tree_latest_mtime(candidate)
    if latest is None:
        return False
    for moment in extra_times:
        if not isinstance(moment, datetime):
            return False
        try:
            latest = max(latest, moment.timestamp())
        except (OverflowError, OSError, ValueError):
            return False
    cutoff = (
        ctx.now - timedelta(seconds=_STALE_SECONDS)
    ).timestamp()
    return latest < cutoff


def _definite_failed(
    record: dict[str, Any],
) -> tuple[bool, datetime | None]:
    result = record.get("result")
    plan = record["plan"]
    if not isinstance(result, dict) or result.get("status") != "failed":
        return False, None
    failure_time = update_install._bounded_record_time(result.get("updated_at"))
    if failure_time is None:
        return False, None
    phase_names = record.get("phase_names")
    if not isinstance(phase_names, (set, frozenset)):
        ok, phase_names = _read_safe_phase_names(Path(plan.state_dir))
        if not ok:
            return False, None
    if not set(phase_names) <= _KNOWN_PHASES:
        return False, None
    unsafe = {
        "old_app_backed_up",
        "new_app_moved",
        "new_process_started",
    }
    switched = {"new_app_moved", "new_process_started"} & set(phase_names)
    if "old_app_restored" in phase_names and not switched:
        return True, failure_time
    if set(phase_names) & unsafe:
        return False, None
    return True, failure_time


def _resolved_failed(
    ctx: _CleanupContext,
    failed_plan: update_install.InstallPlan,
    failure_time: datetime,
) -> bool:
    if not _same_path(Path(failed_plan.install_root), ctx.install_root):
        return False
    target = failed_plan.target
    channel = target.get("channel") if isinstance(target, dict) else None
    if channel not in ("stable", "preview"):
        return False
    failed_key = update_install._safety_version_key(
        target.get("version") if isinstance(target, dict) else None
    )
    if failed_key is None:
        return False
    if ctx.current_identity is None:
        return False
    actual = _actual_installed_identity(ctx.install_root)
    if (
        actual is None
        or not _valid_history_identity(actual)
        or actual != ctx.current_identity
        or actual.get("channel") != channel
    ):
        return False
    try:
        actual_key = update_identity.version_key(actual["version"])
    except ValueError:
        return False
    if actual_key < failed_key:
        return False
    for record in ctx.records:
        if record.get("status") != "success" or record.get("result") is None:
            continue
        success_plan = record["plan"]
        if success_plan.plan_id == failed_plan.plan_id:
            continue
        if not _same_path(Path(success_plan.install_root), ctx.install_root):
            continue
        success_target = success_plan.target
        if not isinstance(success_target, dict):
            continue
        if success_target.get("channel") != channel:
            continue
        success_time = update_install._bounded_record_time(
            record["result"].get("updated_at")
        )
        success_key = update_install._safety_version_key(
            success_target.get("version")
        )
        if (
            success_time is None
            or success_key is None
            or success_time > ctx.now
            or success_time <= failure_time
            or success_key < failed_key
            or actual_key < success_key
        ):
            continue
        if _plan_manifest(ctx, success_plan) is None:
            continue
        return True
    return False


def _available_manifests(
    ctx: _CleanupContext,
) -> dict[str, update_manifest.UpdateManifest]:
    if ctx.manifests_by_sha is not None:
        return ctx.manifests_by_sha
    manifests: dict[str, update_manifest.UpdateManifest] = {}
    if ctx.current_manifest is not None:
        manifests[ctx.current_manifest.package_sha256] = ctx.current_manifest
    for record in ctx.records:
        manifest = _plan_manifest(ctx, record["plan"])
        if manifest is not None:
            manifests.setdefault(manifest.package_sha256, manifest)
    ctx.manifests_by_sha = manifests
    return manifests


def _find_orphan_manifest(
    ctx: _CleanupContext, candidate: Path
) -> tuple[update_manifest.UpdateManifest, str] | None:
    zip_path = candidate / _PACKAGE_ZIP
    if not _safe_regular_file(zip_path):
        return None
    try:
        size = zip_path.stat().st_size
        manifests = dict(_available_manifests(ctx))
        proof = _read_download_proof(ctx.install_root, candidate.name, ctx.source)
        if proof is not None:
            manifests.setdefault(proof.package_sha256, proof)
        candidates = [
            manifest
            for manifest in manifests.values()
            if manifest.package_size == size
        ]
        if not candidates:
            return None
        zip_sha = _sha256_file(zip_path)
        for manifest in candidates:
            if manifest.package_sha256 == zip_sha:
                return manifest, zip_sha
        return None
    except Exception:  # noqa: BLE001
        return None


def _assess_staging_candidate(
    ctx: _CleanupContext,
    candidate: Path,
    records: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if ctx.current_download_id == candidate.name:
        return None
    if not _safe_candidate_dir(candidate, ctx.staging_root):
        return None
    if any(
        _plan_protected_paths_overlap(record["plan"], candidate)
        for record in records
    ):
        return None
    references = [
        record
        for record in records
        if _plan_references_candidate(record["plan"], candidate)
    ]
    if len(references) > 1:
        return None
    if len(references) == 1:
        record = references[0]
        plan = record["plan"]
        if not _same_path(Path(plan.staging_dir), candidate):
            return None
        if not _same_path(Path(plan.package_zip), candidate / _PACKAGE_ZIP):
            return None
        status = record.get("status")
        manifest = _plan_manifest(ctx, plan)
        if manifest is None:
            return None
        if status == "success":
            verification = _candidate_matches_manifest(ctx, candidate, manifest)
            if verification is None:
                return None
            return {
                "cleanable": True,
                "manifest": manifest,
                "verification": verification,
                "failure_file": False,
            }
        if status != "failed":
            return None
        definite, failure_time = _definite_failed(record)
        if not definite or failure_time is None:
            return None
        if not _resolved_failed(ctx, plan, failure_time):
            return None
        try:
            entries = {entry.name: entry for entry in candidate.iterdir()}
        except OSError:
            return None
        allowed = {"failure.json", _PACKAGE_ZIP, manifest.package_root}
        if not set(entries) <= allowed:
            return None
        if any(
            is_reparse_point(entry) or entry.is_symlink()
            for entry in entries.values()
        ):
            return None
        has_failure = "failure.json" in entries
        failure_utc: datetime | None = None
        if has_failure:
            failure_ok, failure_utc = _failure_file_time(candidate)
            if not failure_ok:
                return None
        has_zip = _PACKAGE_ZIP in entries
        has_tree = manifest.package_root in entries
        if has_tree and not has_zip:
            return None
        if not has_zip and not has_failure:
            return None
        extra_times: list[datetime] = [failure_time]
        if failure_utc is not None:
            extra_times.append(failure_utc)
        if not _is_stale(ctx, candidate, extra_times):
            return None
        verification = None
        if has_zip:
            verification = _candidate_matches_manifest(
                ctx,
                candidate,
                manifest,
                allow_failure_file=True,
            )
            if verification is None:
                return None
        return {
            "cleanable": True,
            "manifest": manifest,
            "verification": verification,
            "failure_file": has_failure,
        }
    if not _is_stale(ctx, candidate):
        return None
    found = _find_orphan_manifest(ctx, candidate)
    if found is None:
        return None
    manifest, zip_sha = found
    verification = _candidate_matches_manifest(
        ctx, candidate, manifest, known_zip_sha=zip_sha
    )
    if verification is None:
        return None
    return {
        "cleanable": True,
        "manifest": manifest,
        "verification": verification,
        "failure_file": False,
    }


def _can_delete_now(ctx: _CleanupContext) -> bool:
    if _lock_busy(ctx.install_root):
        ctx.busy = True
        return False
    return True


def _staging_entries_ready(
    candidate: Path,
    manifest: update_manifest.UpdateManifest,
    verification: dict[str, Any] | None,
    *,
    failure_file: bool,
    verify_content: bool,
) -> dict[str, Any] | None:
    try:
        ensure_safe_path(candidate)
        if is_reparse_point(candidate) or candidate.is_symlink() or not candidate.is_dir():
            return None
        entries = {entry.name: entry for entry in candidate.iterdir()}
        allowed = {_PACKAGE_ZIP, manifest.package_root}
        if failure_file:
            allowed.add("failure.json")
        if not set(entries) <= allowed:
            return None
        for entry in entries.values():
            ensure_safe_path(entry)
            if is_reparse_point(entry) or entry.is_symlink():
                return None
        if failure_file:
            if "failure.json" not in entries:
                return None
            ok, _utc = _failure_file_time(candidate)
            if not ok:
                return None
        if verification is None:
            if set(entries) != {"failure.json"}:
                return None
            return {"verification": None}
        if _PACKAGE_ZIP not in entries:
            return None
        zip_path = candidate / _PACKAGE_ZIP
        if not _safe_regular_file(zip_path):
            return None
        stat = zip_path.stat()
        expected_stat = verification.get("zip_stat")
        if not isinstance(expected_stat, tuple) or len(expected_stat) != 2:
            return None
        if (
            int(stat.st_size) != int(expected_stat[0])
            or int(stat.st_size) != int(manifest.package_size)
            or int(stat.st_mtime_ns) != int(expected_stat[1])
        ):
            return None
        root = candidate / manifest.package_root
        root_present = os.path.lexists(root)
        had_tree = verification.get("actual_files") is not None
        if root_present != had_tree:
            return None
        actual_files = None
        actual_dirs = None
        if had_tree:
            if manifest.package_root not in entries or not _safe_directory(root):
                return None
            if verify_content:
                actual_files, actual_dirs = _walk_hashed_tree(root)
            else:
                paths, actual_dirs = _list_extracted_tree(root)
                actual_files = {}
                for relative, path in paths.items():
                    actual_files[relative] = (
                        int(path.stat().st_size),
                        "",
                        path,
                    )
            expected_files = verification["expected_files"]
            expected_dirs = verification["expected_dirs"]
            if set(actual_files) != set(expected_files) or actual_dirs != expected_dirs:
                return None
            for relative, (size, digest, _path) in actual_files.items():
                expected = expected_files[relative]
                if int(size) != int(expected[0]):
                    return None
                if verify_content and digest != expected[1]:
                    return None
        return {
            "verification": {
                "expected_files": verification["expected_files"],
                "expected_dirs": verification["expected_dirs"],
                "actual_files": actual_files,
                "actual_dirs": actual_dirs,
                "zip_path": zip_path,
                "zip_stat": (int(stat.st_size), int(stat.st_mtime_ns)),
                "zip_sha": verification.get("zip_sha"),
            }
        }
    except Exception:  # noqa: BLE001
        return None


def _remove_staging_entries(
    candidate: Path,
    manifest: update_manifest.UpdateManifest,
    verification: dict[str, Any] | None,
    *,
    failure_file: bool,
) -> bool:
    try:
        state = _staging_entries_ready(
            candidate,
            manifest,
            verification,
            failure_file=failure_file,
            verify_content=False,
        )
        if state is None:
            return False
        fresh = state["verification"]
        if fresh is None:
            failure_path = candidate / "failure.json"
            if not _valid_failure_file(candidate):
                return False
            ensure_safe_path(failure_path)
            if not _safe_regular_file(failure_path):
                return False
            failure_path.unlink()
        else:
            root = candidate / manifest.package_root
            actual_files = fresh.get("actual_files")
            actual_dirs = fresh.get("actual_dirs")
            expected_files = fresh["expected_files"]
            if actual_files is not None:
                if not isinstance(actual_dirs, set):
                    return False
                for relative in sorted(actual_dirs):
                    directory = root / relative
                    ensure_safe_path(directory)
                    if (
                        is_reparse_point(directory)
                        or directory.is_symlink()
                        or not directory.is_dir()
                    ):
                        return False
                for relative in sorted(actual_files):
                    path = actual_files[relative][2]
                    ensure_safe_path(path)
                    if (
                        is_reparse_point(path)
                        or path.is_symlink()
                        or not path.is_file()
                        or has_multiple_hard_links(path)
                        or path.stat().st_size != int(expected_files[relative][0])
                    ):
                        return False
                for relative in sorted(actual_files):
                    path = actual_files[relative][2]
                    ensure_safe_path(path)
                    if (
                        is_reparse_point(path)
                        or path.is_symlink()
                        or not path.is_file()
                        or has_multiple_hard_links(path)
                    ):
                        return False
                    path.unlink()
                for relative in sorted(
                    actual_dirs, key=lambda item: item.count("/"), reverse=True
                ):
                    directory = root / relative
                    ensure_safe_path(directory)
                    if (
                        is_reparse_point(directory)
                        or directory.is_symlink()
                        or not directory.is_dir()
                    ):
                        return False
                    directory.rmdir()
                ensure_safe_path(root)
                if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
                    return False
                root.rmdir()
            zip_path = candidate / _PACKAGE_ZIP
            if not _safe_regular_file(zip_path):
                return False
            stat = zip_path.stat()
            expected_stat = fresh.get("zip_stat")
            if (
                not isinstance(expected_stat, tuple)
                or len(expected_stat) != 2
                or int(stat.st_size) != int(manifest.package_size)
                or (int(stat.st_size), int(stat.st_mtime_ns))
                != (int(expected_stat[0]), int(expected_stat[1]))
            ):
                return False
            zip_path.unlink()
            if failure_file:
                if not _valid_failure_file(candidate):
                    return False
                failure_path = candidate / "failure.json"
                ensure_safe_path(failure_path)
                if not _safe_regular_file(failure_path):
                    return False
                failure_path.unlink()
        remaining = {entry.name for entry in candidate.iterdir()}
        if remaining:
            return False
        ensure_safe_path(candidate)
        if is_reparse_point(candidate) or candidate.is_symlink() or not candidate.is_dir():
            return False
        candidate.rmdir()
        return not os.path.lexists(candidate)
    except Exception:  # noqa: BLE001
        return False


def _new_context_like(
    ctx: _CleanupContext, *, cleanup_mode: bool
) -> _CleanupContext:
    fresh = _CleanupContext(
        install_root=ctx.install_root,
        staging_root=ctx.staging_root,
        source=ctx.source,
        data_dir=ctx.data_dir,
        credential_root=ctx.credential_root,
        protected_paths=ctx.protected_paths,
        current_identity=ctx.current_identity,
        current_download_id=ctx.current_download_id,
        current_download_metadata_raw=None,
        now=ctx.now,
        cleanup_mode=cleanup_mode,
    )
    fresh.current_manifest = ctx.current_manifest
    return fresh


def _delete_staging_candidate(
    ctx: _CleanupContext,
    candidate: Path,
    assessment: dict[str, Any],
) -> bool:
    try:
        if not _can_delete_now(ctx):
            return False
        if not _same_path(candidate.parent, ctx.staging_root):
            return False
        if not _safe_candidate_dir(candidate, ctx.staging_root):
            return False
        if ctx.current_download_id == candidate.name:
            return False
        if any(
            _overlaps(candidate, path)
            for path in (*_staging_forbidden_roots(ctx), *ctx.protected_paths)
        ):
            return False
        manifest = assessment["manifest"]
        verification = assessment.get("verification")
        failure_file = bool(assessment.get("failure_file"))
        pre = _staging_entries_ready(
            candidate,
            manifest,
            verification,
            failure_file=failure_file,
            verify_content=False,
        )
        if pre is None:
            return False
        if verification is not None:
            if not _write_tree_proof(
                ctx.install_root,
                manifest,
                verification["expected_files"],
                verification["expected_dirs"],
            ):
                return False
        # After writing proof (the side effect), re-read history, signatures,
        # activity, protection, content SHA and staleness from disk again.
        if not _can_delete_now(ctx):
            return False
        history, ok, helper_busy = _scan_history_details(ctx.install_root)
        if not ok:
            if helper_busy:
                ctx.busy = True
            else:
                ctx.failed = True
            return False
        fresh = _new_context_like(ctx, cleanup_mode=True)
        fresh.records = history
        fresh_assessment = _assess_staging_candidate(fresh, candidate, history)
        if fresh_assessment is None:
            return False
        fresh_manifest = fresh_assessment["manifest"]
        if (
            fresh_manifest.package_sha256 != manifest.package_sha256
            or fresh_manifest.package_size != manifest.package_size
            or _manifest_proof_binding(fresh_manifest)
            != _manifest_proof_binding(manifest)
        ):
            return False
        if fresh_assessment.get("verification") is not None:
            if _read_tree_proof(ctx.install_root, fresh_manifest) is None:
                return False
        if any(
            _overlaps(candidate, path)
            for path in (*_staging_forbidden_roots(ctx), *ctx.protected_paths)
        ):
            return False
        if not _can_delete_now(ctx):
            return False
        if not _safe_candidate_dir(candidate, ctx.staging_root):
            return False
        return _remove_staging_entries(
            candidate,
            fresh_manifest,
            fresh_assessment.get("verification"),
            failure_file=bool(fresh_assessment.get("failure_file")),
        )
    except Exception:  # noqa: BLE001
        return False


def _staging_forbidden_roots(ctx: _CleanupContext) -> tuple[Path, ...]:
    values = [
        ctx.data_dir,
        ctx.credential_root,
        ctx.install_root / "app",
        ctx.install_root / "updater",
        ctx.install_root / "backups",
        ctx.install_root / "install-state",
    ]
    return tuple(path for path in values if path is not None)


def _backup_identity_matches(
    candidate: Path, expected: object
) -> bool:
    expected_identity = _identity_dict(expected)
    if expected_identity is None or not _valid_history_identity(expected_identity):
        return False
    identity_path = candidate / "_internal" / "build_identity.json"
    if not _safe_regular_file(identity_path):
        return False
    try:
        raw = strict_json_loads(identity_path.read_bytes(), package=True)
    except Exception:  # noqa: BLE001
        return False
    actual = _identity_dict(raw)
    if actual is None or not _valid_history_identity(actual):
        return False
    return actual == expected_identity


def _backup_paths_protected(
    ctx: _CleanupContext,
    candidate: Path,
    own_plan: update_install.InstallPlan,
    records: list[dict[str, Any]],
) -> bool:
    if not _same_path(candidate.parent, ctx.backups_root):
        return True
    for path in (
        ctx.data_dir,
        ctx.credential_root,
        ctx.install_root / "app",
        ctx.install_root / "updater",
        ctx.install_root / "install-state",
        ctx.install_root / update_paths.UPDATES_DIR_NAME,
        *ctx.protected_paths,
    ):
        if path is not None and _overlaps(candidate, path):
            return True
    for record in records:
        plan = record["plan"]
        values = [
            plan.data_dir,
            plan.credential_root,
            plan.install_app_dir,
            plan.state_dir,
            plan.metadata_path,
            plan.helper_path,
            plan.new_app_path,
            plan.staging_dir,
            plan.package_zip,
        ]
        if getattr(plan, "release_config", ""):
            values.append(plan.release_config)
        if plan.plan_id != own_plan.plan_id:
            values.append(plan.backup_dir)
        else:
            if not _same_path(Path(plan.backup_dir), candidate):
                return True
        for value in values:
            try:
                if _overlaps(candidate, Path(value)):
                    return True
            except (OSError, TypeError, ValueError):
                return True
    return False


def _manifest_proof_key(manifest: update_manifest.UpdateManifest) -> tuple[Any, ...]:
    binding = _manifest_proof_binding(manifest)
    return (
        manifest.package_sha256,
        manifest.package_size,
        tuple((key, binding[key]) for key in _TREE_PROOF_MANIFEST_KEYS),
    )


def _tree_proof_cached(
    ctx: _CleanupContext,
    manifest: update_manifest.UpdateManifest,
    plan: update_install.InstallPlan | None = None,
) -> dict[str, Any] | None:
    key = _manifest_proof_key(manifest)
    if key in ctx.tree_proof_cache:
        return ctx.tree_proof_cache[key]
    proof: dict[str, Any] | None = None
    try:
        zip_path = Path(plan.package_zip) if plan is not None else None
        if zip_path is not None and os.path.lexists(zip_path):
            if (
                _safe_regular_file(zip_path)
                and zip_path.stat().st_size == manifest.package_size
                and _sha256_file(zip_path) == manifest.package_sha256
            ):
                expected_files, expected_dirs = _expected_tree_cached(
                    ctx, zip_path, manifest
                )
                proof = {
                    "schema_version": _TREE_PROOF_SCHEMA,
                    "package_sha256": manifest.package_sha256,
                    "package_size": manifest.package_size,
                    "tree_sha256": _tree_digest(expected_files, expected_dirs),
                    "file_count": len(expected_files),
                    "dir_count": len(expected_dirs),
                    "total_bytes": sum(
                        int(value[0]) for value in expected_files.values()
                    ),
                    "manifest": _manifest_proof_binding(manifest),
                }
        else:
            proof = _read_tree_proof(ctx.install_root, manifest)
    except Exception:  # noqa: BLE001
        proof = None
    ctx.tree_proof_cache[key] = proof
    return proof


def _assess_backup_candidate(
    ctx: _CleanupContext,
    candidate: Path,
    records: list[dict[str, Any]],
    plans_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    try:
        if not _safe_candidate_dir(candidate, ctx.backups_root):
            return None
        record = plans_by_id.get(candidate.name)
        if record is None:
            return None
        plan = record["plan"]
        if plan.plan_id != candidate.name:
            return None
        if not _same_path(Path(plan.backup_dir), candidate):
            return None
        if record.get("status") != "success" or record.get("result") is None:
            return None
        result = record["result"]
        if not update_install.valid_success_receipt(plan, result):
            return None
        success_time = update_install._bounded_record_time(result.get("updated_at"))
        if success_time is None or success_time > ctx.now:
            return None
        if _plan_manifest(ctx, plan) is None:
            return None
        current = plan.current
        if not _backup_identity_matches(candidate, current):
            return None
        if _backup_paths_protected(ctx, candidate, plan, records):
            return None
        proofs: list[tuple[dict[str, Any], update_manifest.UpdateManifest]] = []
        for other in records:
            if other["plan"].plan_id == plan.plan_id:
                continue
            if other.get("status") != "success" or other.get("result") is None:
                continue
            other_plan = other["plan"]
            if not update_install.valid_success_receipt(
                other_plan, other["result"]
            ):
                continue
            target = other_plan.target
            if not isinstance(target, dict):
                continue
            for key in (
                "app_id",
                "channel",
                "version",
                "build_id",
                "package_format",
                "platform",
                "arch",
                "database_revision",
            ):
                if target.get(key) != current.get(key):
                    break
            else:
                other_time = update_install._bounded_record_time(
                    other["result"].get("updated_at")
                )
                if (
                    other_time is None
                    or other_time > ctx.now
                    or not (other_time < success_time)
                ):
                    continue
                other_manifest = _plan_manifest(ctx, other_plan)
                if other_manifest is None:
                    continue
                proof = _tree_proof_cached(ctx, other_manifest, other_plan)
                if proof is not None:
                    proofs.append((proof, other_manifest))
        if not proofs:
            return None
        actual_files, actual_dirs = _walk_hashed_tree(candidate)
        if actual_dirs != _expected_dirs(actual_files.keys()):
            return None
        digest = _tree_digest(actual_files, actual_dirs)
        total_bytes = sum(int(value[0]) for value in actual_files.values())
        for proof, other_manifest in proofs:
            if not (
                proof.get("tree_sha256") == digest
                and proof.get("file_count") == len(actual_files)
                and proof.get("dir_count") == len(actual_dirs)
                and proof.get("total_bytes") == total_bytes
            ):
                continue
            try:
                update_manifest._validate_package_manifest(
                    candidate, other_manifest
                )
            except Exception:  # noqa: BLE001
                continue
            return {
                "success_time": success_time,
                "proof": proof,
                "package_manifest": other_manifest,
                "tree_digest": digest,
                "actual_files": actual_files,
                "actual_dirs": actual_dirs,
            }
        return None
    except Exception:  # noqa: BLE001
        return None


def _delete_verified_backup(
    ctx: _CleanupContext,
    candidate: Path,
    latest_candidate: Path,
    records: list[dict[str, Any]],
    plans_by_id: dict[str, dict[str, Any]],
) -> bool:
    try:
        if not _can_delete_now(ctx):
            return False
        fresh_records, ok, busy = _scan_history_details(ctx.install_root)
        if not ok:
            if busy:
                ctx.busy = True
            else:
                ctx.failed = True
            return False
        fresh_by_id = {record["plan"].plan_id: record for record in fresh_records}
        fresh_ctx = _new_context_like(ctx, cleanup_mode=True)
        fresh_ctx.records = fresh_records
        fresh = _assess_backup_candidate(
            fresh_ctx, candidate, fresh_records, fresh_by_id
        )
        if fresh is None:
            return False
        latest = _assess_backup_candidate(
            fresh_ctx, latest_candidate, fresh_records, fresh_by_id
        )
        if latest is None:
            return False
        if not (fresh["success_time"] < latest["success_time"]):
            return False
        if not _can_delete_now(ctx):
            return False
        if not _safe_candidate_dir(candidate, ctx.backups_root):
            return False
        actual_files, actual_dirs = _walk_hashed_tree(candidate)
        if actual_dirs != _expected_dirs(actual_files.keys()):
            return False
        digest = _tree_digest(actual_files, actual_dirs)
        total_bytes = sum(int(value[0]) for value in actual_files.values())
        if (
            digest != fresh["tree_digest"]
            or actual_dirs != fresh["actual_dirs"]
            or set(actual_files) != set(fresh["actual_files"])
            or total_bytes != fresh["proof"]["total_bytes"]
        ):
            return False
        for relative, (size, file_digest, _path) in actual_files.items():
            existing = fresh["actual_files"][relative]
            if int(size) != int(existing[0]) or file_digest != existing[1]:
                return False
        try:
            update_manifest._validate_package_manifest(
                candidate, fresh["package_manifest"]
            )
        except Exception:  # noqa: BLE001
            return False
        for relative in sorted(actual_files):
            path = actual_files[relative][2]
            ensure_safe_path(path)
            if (
                is_reparse_point(path)
                or path.is_symlink()
                or not path.is_file()
                or has_multiple_hard_links(path)
                or path.stat().st_size != int(fresh["actual_files"][relative][0])
            ):
                return False
        for relative in sorted(actual_dirs):
            directory = candidate / relative
            ensure_safe_path(directory)
            if (
                is_reparse_point(directory)
                or directory.is_symlink()
                or not directory.is_dir()
            ):
                return False
        if not _can_delete_now(ctx):
            return False
        for relative in sorted(actual_files):
            path = actual_files[relative][2]
            ensure_safe_path(path)
            if (
                is_reparse_point(path)
                or path.is_symlink()
                or not path.is_file()
                or has_multiple_hard_links(path)
            ):
                return False
            path.unlink()
        for relative in sorted(
            actual_dirs, key=lambda item: item.count("/"), reverse=True
        ):
            directory = candidate / relative
            ensure_safe_path(directory)
            if (
                is_reparse_point(directory)
                or directory.is_symlink()
                or not directory.is_dir()
            ):
                return False
            directory.rmdir()
        ensure_safe_path(candidate)
        if is_reparse_point(candidate) or candidate.is_symlink() or not candidate.is_dir():
            return False
        candidate.rmdir()
        return not os.path.lexists(candidate)
    except Exception:  # noqa: BLE001
        return False


def _managed_storage_entries(
    root: Path, pattern: re.Pattern[str]
) -> list[Path]:
    """Only ordinary direct managed directories; links/files are never counted."""
    entries: list[Path] = []
    ensure_safe_path(root)
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if not pattern.fullmatch(entry.name):
            continue
        try:
            ensure_safe_path(entry)
            if is_reparse_point(entry) or entry.is_symlink():
                continue
            if entry.is_dir():
                entries.append(entry)
        except (OSError, PathSafetyError):
            continue
    return entries


def _run_storage(
    *,
    cleanup_mode: bool,
    staging_root: str | Path | None,
    install_root: str | Path,
    source: Any,
    data_dir: str | Path | None,
    credential_root: str | Path | None,
    protected_paths: Iterable[str | Path],
    current_identity: object,
    current_download_id: str | None,
    current_download_metadata_raw: object,
    now: object,
    include_backups: bool,
    force_busy: bool = False,
) -> tuple[dict[str, Any], list[str], list[str]]:
    cache_metrics = _metrics()
    backup_metrics = _metrics()
    summary = _combine_metrics(cache_metrics, backup_metrics)
    removed_names: list[str] = []
    kept_names: list[str] = []
    try:
        install = Path(os.path.abspath(str(install_root)))
        staging = (
            Path(os.path.abspath(str(staging_root)))
            if staging_root is not None
            else install / update_paths.UPDATES_DIR_NAME / update_paths.STAGING_DIR_NAME
        )
        data = Path(os.path.abspath(str(data_dir))) if data_dir is not None else None
        credential = (
            Path(os.path.abspath(str(credential_root)))
            if credential_root is not None
            else None
        )
        protected = tuple(
            Path(os.path.abspath(str(path))) for path in protected_paths
        )
        moment = _now_utc(now)
        if moment is None:
            summary["failed"] = True
            return summary, removed_names, kept_names
        ctx = _CleanupContext(
            install_root=install,
            staging_root=staging,
            source=source,
            data_dir=data,
            credential_root=credential,
            protected_paths=protected,
            current_identity=current_identity,
            current_download_id=current_download_id,
            current_download_metadata_raw=current_download_metadata_raw,
            now=moment,
            cleanup_mode=cleanup_mode,
        )
        if not _safe_directory(install):
            ctx.failed = True
        canonical_staging = (
            install / update_paths.UPDATES_DIR_NAME / update_paths.STAGING_DIR_NAME
        )
        staging_present = os.path.lexists(str(staging))
        staging_ok = _same_path(staging, canonical_staging) and (
            not staging_present or _safe_directory(staging)
        )
        if not staging_ok:
            ctx.failed = True
        staging_exists = staging_ok and _safe_directory(staging)
        backups_root = install / "backups"
        backups_ok = True
        if os.path.lexists(str(backups_root)):
            if not _safe_directory(backups_root):
                backups_ok = False
                ctx.failed = True
        backups_exists = include_backups and backups_ok and _safe_directory(backups_root)
        if ctx.failed:
            summary["failed"] = True
            return summary, removed_names, kept_names

        staging_entries: list[Path] = []
        if staging_exists:
            try:
                staging_entries = _managed_storage_entries(
                    staging, _DOWNLOAD_ID_RE
                )
            except (OSError, PathSafetyError):
                ctx.failed = True
        backup_entries: list[Path] = []
        if backups_exists:
            try:
                backup_entries = _managed_storage_entries(
                    backups_root, _PLAN_ID_RE
                )
            except (OSError, PathSafetyError):
                ctx.failed = True
        updates_root = install / update_paths.UPDATES_DIR_NAME
        for extra_root in (
            updates_root,
            _tree_proof_dir(install),
            _download_proof_dir(install),
        ):
            if os.path.lexists(extra_root) and not _safe_directory(extra_root):
                ctx.failed = True
        if ctx.failed:
            summary["failed"] = True
            return summary, removed_names, kept_names

        staging_occ: dict[str, tuple[int, bool]] = {}
        for entry in staging_entries:
            bytes_value, safe = _occupancy(entry)
            staging_occ[entry.name] = (bytes_value, safe)
            cache_metrics["total_count"] += 1
            cache_metrics["total_bytes"] += bytes_value
        backup_occ: dict[str, tuple[int, bool]] = {}
        for entry in backup_entries:
            bytes_value, safe = _occupancy(entry)
            backup_occ[entry.name] = (bytes_value, safe)
            backup_metrics["total_count"] += 1
            backup_metrics["total_bytes"] += bytes_value

        busy = force_busy or _lock_busy(install)
        if not busy and not ctx.failed:
            history, ok, helper_busy = _scan_history_details(install)
            if ok:
                ctx.records = history
            elif helper_busy:
                busy = True
            else:
                ctx.failed = True
        if busy:
            ctx.busy = True
        if busy or ctx.failed or not staging_ok or not backups_ok:
            kept_names = [entry.name for entry in staging_entries]
            cache_metrics["retained_count"] = cache_metrics["total_count"]
            backup_metrics["retained_count"] = backup_metrics["total_count"]
            summary = _combine_metrics(cache_metrics, backup_metrics)
            summary["busy"] = bool(ctx.busy or force_busy)
            summary["failed"] = bool(ctx.failed)
            return summary, removed_names, kept_names

        staging_forbidden = _staging_forbidden_roots(ctx)
        if any(_overlaps(staging, path) for path in staging_forbidden):
            ctx.failed = True
            kept_names = [entry.name for entry in staging_entries]
            cache_metrics["retained_count"] = cache_metrics["total_count"]
            backup_metrics["retained_count"] = backup_metrics["total_count"]
            summary = _combine_metrics(cache_metrics, backup_metrics)
            summary["failed"] = True
            return summary, removed_names, kept_names

        for entry in staging_entries:
            name = entry.name
            bytes_value, safe = staging_occ[name]
            kept_names.append(name)
            if not safe:
                continue
            if any(_overlaps(entry, path) for path in staging_forbidden):
                continue
            if any(_overlaps(entry, path) for path in ctx.protected_paths):
                continue
            assessment = _assess_staging_candidate(ctx, entry, ctx.records)
            if assessment is None:
                continue
            cache_metrics["cleanable_count"] += 1
            cache_metrics["cleanable_bytes"] += bytes_value
            if cleanup_mode:
                if _delete_staging_candidate(ctx, entry, assessment):
                    cache_metrics["cleaned_count"] += 1
                    cache_metrics["cleaned_bytes"] += bytes_value
                    if name in kept_names:
                        kept_names.remove(name)
                    removed_names.append(name)
            if ctx.busy:
                break

        if include_backups and backups_exists and not ctx.busy:
            plans_by_id = {record["plan"].plan_id: record for record in ctx.records}
            assessments: dict[str, dict[str, Any] | None] = {}
            usable: list[tuple[datetime, Path]] = []
            for entry in backup_entries:
                bytes_value, safe = backup_occ[entry.name]
                if not safe:
                    continue
                assessment = _assess_backup_candidate(
                    ctx, entry, ctx.records, plans_by_id
                )
                assessments[entry.name] = assessment
                if assessment is not None:
                    usable.append((assessment["success_time"], entry))
            if usable:
                latest_time = max(item[0] for item in usable)
                latest_candidates = [
                    entry for moment_value, entry in usable if moment_value == latest_time
                ]
                latest_candidate = sorted(latest_candidates, key=lambda item: item.name)[0]
                for entry in backup_entries:
                    assessment = assessments.get(entry.name)
                    if assessment is None:
                        continue
                    if not (assessment["success_time"] < latest_time):
                        continue
                    bytes_value, _safe = backup_occ[entry.name]
                    backup_metrics["cleanable_count"] += 1
                    backup_metrics["cleanable_bytes"] += bytes_value
                    if cleanup_mode:
                        if _delete_verified_backup(
                            ctx,
                            entry,
                            latest_candidate,
                            ctx.records,
                            plans_by_id,
                        ):
                            backup_metrics["cleaned_count"] += 1
                            backup_metrics["cleaned_bytes"] += bytes_value
                    if ctx.busy or ctx.failed:
                        break
        cache_metrics["retained_count"] = cache_metrics["total_count"] - (
            cache_metrics["cleaned_count"]
            if cleanup_mode
            else cache_metrics["cleanable_count"]
        )
        backup_metrics["retained_count"] = backup_metrics["total_count"] - (
            backup_metrics["cleaned_count"]
            if cleanup_mode
            else backup_metrics["cleanable_count"]
        )
        summary = _combine_metrics(cache_metrics, backup_metrics)
        summary["busy"] = bool(ctx.busy or force_busy)
        summary["failed"] = bool(ctx.failed)
        return summary, removed_names, kept_names
    except Exception:  # noqa: BLE001
        cache_metrics["retained_count"] = cache_metrics["total_count"]
        backup_metrics["retained_count"] = backup_metrics["total_count"]
        summary = _combine_metrics(cache_metrics, backup_metrics)
        summary["failed"] = True
        return summary, removed_names, kept_names


def cleanup_old_downloads(
    *,
    staging_root: str | Path,
    install_root: str | Path,
    source: Any,
    data_dir: str | Path | None = None,
    credential_root: str | Path | None = None,
    protected_paths: Iterable[str | Path] = (),
    current_identity: object = None,
    current_download_id: str | None = None,
    current_download_metadata_raw: object = None,
    now: object = None,
) -> dict[str, list[str]]:
    """Compatibility download-id API using the unified safe cleanup core."""
    if not _CLEANUP_LOCK.acquire(blocking=False):
        return {"removed": [], "kept": []}
    try:
        _summary, removed, kept = _run_storage(
            cleanup_mode=True,
            staging_root=staging_root,
            install_root=install_root,
            source=source,
            data_dir=data_dir,
            credential_root=credential_root,
            protected_paths=protected_paths,
            current_identity=current_identity,
            current_download_id=current_download_id,
            current_download_metadata_raw=current_download_metadata_raw,
            now=now,
            include_backups=False,
        )
        return {"removed": removed, "kept": kept}
    finally:
        _CLEANUP_LOCK.release()


def scan_update_storage(
    *,
    install_root: str | Path,
    source: Any,
    staging_root: str | Path | None = None,
    data_dir: str | Path | None = None,
    credential_root: str | Path | None = None,
    protected_paths: Iterable[str | Path] = (),
    current_identity: object = None,
    current_download_id: str | None = None,
    current_download_metadata_raw: object = None,
    now: object = None,
) -> dict[str, Any]:
    """Read-only sanitized storage summary; never writes proofs or deletes."""
    summary, _removed, _kept = _run_storage(
        cleanup_mode=False,
        staging_root=staging_root,
        install_root=install_root,
        source=source,
        data_dir=data_dir,
        credential_root=credential_root,
        protected_paths=protected_paths,
        current_identity=current_identity,
        current_download_id=current_download_id,
        current_download_metadata_raw=current_download_metadata_raw,
        now=now,
        include_backups=True,
    )
    return summary


def cleanup_update_storage(
    *,
    install_root: str | Path,
    source: Any,
    staging_root: str | Path | None = None,
    data_dir: str | Path | None = None,
    credential_root: str | Path | None = None,
    protected_paths: Iterable[str | Path] = (),
    current_identity: object = None,
    current_download_id: str | None = None,
    current_download_metadata_raw: object = None,
    now: object = None,
    include_backups: bool = True,
) -> dict[str, Any]:
    """Synchronous bounded cleanup for managed cache and verified backups."""
    if not _CLEANUP_LOCK.acquire(blocking=False):
        summary, _removed, _kept = _run_storage(
            cleanup_mode=False,
            staging_root=staging_root,
            install_root=install_root,
            source=source,
            data_dir=data_dir,
            credential_root=credential_root,
            protected_paths=protected_paths,
            current_identity=current_identity,
            current_download_id=current_download_id,
            current_download_metadata_raw=current_download_metadata_raw,
            now=now,
            include_backups=include_backups,
            force_busy=True,
        )
        summary["busy"] = True
        return summary
    try:
        summary, _removed, _kept = _run_storage(
            cleanup_mode=True,
            staging_root=staging_root,
            install_root=install_root,
            source=source,
            data_dir=data_dir,
            credential_root=credential_root,
            protected_paths=protected_paths,
            current_identity=current_identity,
            current_download_id=current_download_id,
            current_download_metadata_raw=current_download_metadata_raw,
            now=now,
            include_backups=include_backups,
        )
        return summary
    finally:
        _CLEANUP_LOCK.release()


def start_background_cleanup(**kwargs: Any) -> threading.Thread | None:
    """Run one cleanup off the UI/main thread; all errors are swallowed."""
    def worker() -> None:
        try:
            cleanup_old_downloads(**kwargs)
        except Exception:  # noqa: BLE001 - cleanup is best effort only
            return

    try:
        thread = threading.Thread(
            target=worker,
            name="update-cache-cleanup",
            daemon=True,
        )
        thread.start()
        return thread
    except Exception:  # noqa: BLE001
        return None
