"""Bounded cleanup for U1 verified extraction copies and old download caches.

Cleaning is deliberately conservative:

- U1 only removes the extraction tree it just verified, using that verified
  file list, never the ZIP and never a failed verification scene.
- Old ``<install_root>/updates/staging/<24hex>`` downloads are removed only
  when an install-state plan proves a completed success receipt, its signed
  metadata matches, the ZIP size/SHA matches, the extracted tree (if still
  present) exactly matches that ZIP, and no other plan/active path references
  the download.
- Everything runs off the UI thread; any unverifiable/unsafe case is kept.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import zipfile
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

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


def _list_extracted_tree(root: Path) -> tuple[dict[str, Path], set[str]]:
    """Walk one extracted tree without following or accepting links/hardlinks."""
    ensure_safe_path(root)
    if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
        raise PathSafetyError("解压树根不是安全目录")
    files: dict[str, Path] = {}
    dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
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
    for value in (
        plan.data_dir,
        plan.credential_root,
        plan.install_app_dir,
        plan.backup_dir,
        plan.state_dir,
        plan.metadata_path,
        plan.helper_path,
        plan.new_app_path,
    ):
        try:
            if _overlaps(candidate, Path(value)):
                return True
        except (OSError, TypeError, ValueError):
            return True
    return False


def _scan_history(install_root: Path) -> tuple[list[dict[str, Any]], bool]:
    """Load all install-state records; invalid/unknown history disables cleanup."""
    state_root = install_root / "install-state"
    records: list[dict[str, Any]] = []
    if not state_root.is_dir() or is_reparse_point(state_root) or state_root.is_symlink():
        return records, False if state_root.exists() else True
    try:
        ensure_safe_path(state_root)
        states = sorted(state_root.iterdir())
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
        ):
            return records, False
        metadata_path = state / "update_metadata.json"
        if metadata_path.exists() and not _safe_regular_file(metadata_path):
            return records, False
        helper_path = state / "helper-process.json"
        if helper_path.exists():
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
        if result_path.exists():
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
        if result is not None and result.get("status") == "success":
            if not update_install.valid_success_receipt(plan, result):
                return records, False
            if update_install._bounded_record_time(result.get("updated_at")) is None:
                return records, False
        records.append(
            {
                "plan": plan,
                "result": result,
                "status": result.get("status") if result else None,
            }
        )
    return records, True


def _candidate_cleanup(
    candidate: Path,
    manifest: update_manifest.UpdateManifest,
) -> bool:
    """Verify a historical candidate and delete only its proven entries."""
    try:
        if is_reparse_point(candidate) or candidate.is_symlink() or not candidate.is_dir():
            return False
        ensure_safe_path(candidate)
        entries = {entry.name: entry for entry in candidate.iterdir()}
        if not set(entries) <= {_PACKAGE_ZIP, manifest.package_root}:
            return False
        if any(is_reparse_point(entry) or entry.is_symlink() for entry in entries.values()):
            return False
        zip_path = candidate / _PACKAGE_ZIP
        if not _safe_regular_file(zip_path):
            return False
        if zip_path.stat().st_size != manifest.package_size:
            return False
        if _sha256_file(zip_path) != manifest.package_sha256:
            return False
        expected_files, expected_dirs = _expected_zip_tree(zip_path, manifest)
        root = candidate / manifest.package_root
        actual_files: dict[str, Path] | None = None
        actual_dirs: set[str] | None = None
        if root.exists() or root.is_symlink():
            if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
                return False
            actual_files, actual_dirs = _list_extracted_tree(root)
            if set(actual_files) != set(expected_files) or actual_dirs != expected_dirs:
                return False
            for relative, (size, digest) in expected_files.items():
                path = actual_files.get(relative)
                if (
                    path is None
                    or path.stat().st_size != size
                    or _sha256_file(path) != digest
                ):
                    return False
        if actual_files is not None:
            assert actual_dirs is not None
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
            for relative in sorted(
                actual_dirs, key=lambda item: item.count("/"), reverse=True
            ):
                directory = root / relative
                if (
                    is_reparse_point(directory)
                    or directory.is_symlink()
                    or not directory.is_dir()
                ):
                    return False
                directory.rmdir()
            if is_reparse_point(root) or root.is_symlink() or not root.is_dir():
                return False
            root.rmdir()
        if not _safe_regular_file(zip_path):
            return False
        zip_path.unlink()
        if is_reparse_point(candidate) or candidate.is_symlink() or not candidate.is_dir():
            return False
        candidate.rmdir()
        return True
    except Exception:  # noqa: BLE001 - cleanup failure keeps what remains
        return False


def _cleanup_locked(
    *,
    staging_root: Path,
    install_root: Path,
    source: Any,
    data_dir: Path | None,
    credential_root: Path | None,
    protected_paths: tuple[Path, ...],
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {"removed": [], "kept": []}
    canonical_staging = (
        install_root / update_paths.UPDATES_DIR_NAME / update_paths.STAGING_DIR_NAME
    )
    if not _same_path(staging_root, canonical_staging):
        return result
    try:
        ensure_safe_path(staging_root)
        ensure_safe_path(install_root)
    except (OSError, PathSafetyError):
        return result
    try:
        if (
            is_reparse_point(staging_root)
            or staging_root.is_symlink()
            or not staging_root.is_dir()
            or is_reparse_point(install_root)
            or install_root.is_symlink()
            or not install_root.is_dir()
        ):
            return result
        candidates = sorted(
            entry
            for entry in staging_root.iterdir()
            if _DOWNLOAD_ID_RE.fullmatch(entry.name)
            and entry.is_dir()
            and not entry.is_symlink()
            and not is_reparse_point(entry)
        )
    except (OSError, PathSafetyError):
        return result
    names = [entry.name for entry in candidates]
    if not candidates:
        return result
    forbidden_roots = [
        path
        for path in (
            data_dir,
            credential_root,
            install_root / "app",
            install_root / "updater",
            install_root / "backups",
            install_root / "install-state",
        )
        if path is not None
    ]
    if any(_overlaps(staging_root, path) for path in forbidden_roots):
        result["kept"] = names
        return result
    lock_path = install_root / ".update-install.lock"
    try:
        if lock_path.exists() and not update_process.probe_file_not_occupied(lock_path):
            result["kept"] = names
            return result
    except Exception:  # noqa: BLE001 - busy/unknown helper keeps everything
        result["kept"] = names
        return result
    records, history_ok = _scan_history(install_root)
    if not history_ok:
        result["kept"] = names
        return result
    for candidate in candidates:
        name = candidate.name
        try:
            if not _same_path(candidate.parent, staging_root):
                result["kept"].append(name)
                continue
            if any(_overlaps(candidate, path) for path in (*forbidden_roots, *protected_paths)):
                result["kept"].append(name)
                continue
            if any(
                _plan_protected_paths_overlap(record["plan"], candidate)
                for record in records
            ):
                result["kept"].append(name)
                continue
            references = [
                record
                for record in records
                if _plan_references_candidate(record["plan"], candidate)
            ]
            if len(references) != 1:
                result["kept"].append(name)
                continue
            record = references[0]
            if record["status"] != "success" or record["result"] is None:
                result["kept"].append(name)
                continue
            plan = record["plan"]
            if not _same_path(Path(plan.staging_dir), candidate):
                result["kept"].append(name)
                continue
            if not _same_path(Path(plan.package_zip), candidate / _PACKAGE_ZIP):
                result["kept"].append(name)
                continue
            manifest = _verify_plan_manifest(plan, source)
            if manifest is None:
                result["kept"].append(name)
                continue
            if _candidate_cleanup(candidate, manifest):
                result["removed"].append(name)
            else:
                result["kept"].append(name)
        except Exception:  # noqa: BLE001 - never fail the update for cleanup
            result["kept"].append(name)
    return result


def cleanup_old_downloads(
    *,
    staging_root: str | Path,
    install_root: str | Path,
    source: Any,
    data_dir: str | Path | None = None,
    credential_root: str | Path | None = None,
    protected_paths: Iterable[str | Path] = (),
) -> dict[str, list[str]]:
    """Remove only provably historical successful download directories."""
    staging = Path(os.path.abspath(str(staging_root)))
    install = Path(os.path.abspath(str(install_root)))
    data = Path(os.path.abspath(str(data_dir))) if data_dir is not None else None
    credential = (
        Path(os.path.abspath(str(credential_root)))
        if credential_root is not None
        else None
    )
    protected = tuple(Path(os.path.abspath(str(path))) for path in protected_paths)
    if not _CLEANUP_LOCK.acquire(blocking=False):
        return {"removed": [], "kept": []}
    try:
        return _cleanup_locked(
            staging_root=staging,
            install_root=install,
            source=source,
            data_dir=data,
            credential_root=credential,
            protected_paths=protected,
        )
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
