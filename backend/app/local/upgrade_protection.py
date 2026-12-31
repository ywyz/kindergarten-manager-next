"""UP G2-02: pre-upgrade complete protection point for known old heads.

This module is an independent callable path (wired into startup only in the
next batch).  It freezes the already-verified pre-D2 SQLite bytes plus every
registered managed resource into one plaintext Format 1 ``.kgmbackup`` package
under ``<data_root>/migration-backups/<operation_id>/pre-upgrade.kgmbackup``.

Only the new operation directory and its children are created with the
current-user + SYSTEM protected DACL.  Existing directories, the pre-D2 SQLite
and its manifest are only read and verified: their ACLs are never modified,
and any other ordinary-user ACE, link/reparse alias or unverifiable security
descriptor refuses the operation before migration.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wtypes
import hashlib
import json
import msvcrt
import os
import re
import secrets
import shutil
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping
from urllib.parse import quote

from alembic.script import ScriptDirectory

from app.local import (
    backup_barrier,
    backup_format,
    backup_fs,
    backup_validate,
    credentials,
    d1_digest,
)
from app.local.backup_snapshot import (
    ProtectionPackageVerification,
    SnapshotProgress,
    SnapshotService,
    StagedProtectionPackage,
)
from app.local.errors import (
    LocalDatabaseStateError,
    LocalError,
    LocalValidationError,
)
from app.local.migrate import alembic_config, head_revision

PROTECTION_NOTICE = (
    "升级前将保存一份包含照片的本机完整备份。"
    "它没有设置备份密码，请勿直接分享。"
)
MIGRATION_BACKUP_DIR = "migration-backups"
PACKAGE_FILENAME = "pre-upgrade.kgmbackup"
_OPERATION_ID = re.compile(r"^[0-9a-f]{32}$")
_BACKUP_NAME = re.compile(r"^pre-D2-(\d{8}T\d{6}Z)-([0-9a-f]{16})\.sqlite$")
_BACKUP_MANIFEST_NAME = re.compile(
    r"^pre-D2-(\d{8}T\d{6}Z)-([0-9a-f]{16})\.manifest\.json$"
)
_STAMP = re.compile(r"^\d{8}T\d{6}Z$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SID_SYSTEM = credentials.SID_SYSTEM
_SID_ADMINISTRATORS = "S-1-5-32-544"
_SID_OWNER_RIGHTS = "S-1-3-4"
_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
_SCHEMA_SCRATCH_BOUND_BYTES = 32 * 1024 * 1024
_MAINTENANCE_RESERVE_BYTES = 8 * 1024 * 1024
_MANIFEST_PREFIX_BUDGET = 128 * 1024
_MANIFEST_ENTRY_BUDGET = 4096
_ZIP_OVERHEAD_FIXED = 8192
_ZIP_MEMBER_OVERHEAD_BUDGET = 4096
_PRE_D2_MANIFEST_LIMIT = 1024 * 1024
_STATE_VERSION = 1
_STATE_FILE_RE = re.compile(
    r"^state-(\d{4})-(intent|protected|migrating|committed_pending_verify|verified|aborted)\.json$"
)
_PHASE_SEQUENCE = {
    "intent": 1,
    "protected": 2,
    "migrating": 3,
    "committed_pending_verify": 4,
    "verified": 5,
}
_STATE_FIELDS = frozenset(
    {
        "record_version",
        "operation_id",
        "root_binding",
        "group_binding",
        "source_head",
        "target_head",
        "app_version",
        "source_identity",
        "phase",
        "sequence",
        "previous_integrity",
        "utc",
        "pre_d2_backup",
        "pre_d2_manifest",
        "protection_package",
        "source_schema_sha256",
        "source_digest",
        "resource_manifest_sha256",
        "resource_count",
        "resource_bytes",
        "last_verification",
        "aborted_reason",
        "verification_marker_sha256",
        "integrity",
    }
)
_IMMUTABLE_STATE_FIELDS = (
    "record_version",
    "operation_id",
    "root_binding",
    "group_binding",
    "source_head",
    "target_head",
    "app_version",
    "source_identity",
    "pre_d2_backup",
    "pre_d2_manifest",
    "protection_package",
    "source_schema_sha256",
    "source_digest",
    "resource_manifest_sha256",
    "resource_count",
    "resource_bytes",
)
_CORE_IMMUTABLE_STATE_FIELDS = _IMMUTABLE_STATE_FIELDS[:8]
_PROTECTION_IMMUTABLE_STATE_FIELDS = _IMMUTABLE_STATE_FIELDS[8:]
_MIGRATION_GROWTH_RESERVE_BYTES = 64 * 1024 * 1024
_PRE_D2_MANIFEST_RESERVE_BYTES = 64 * 1024
_STATE_FILE_LIMIT = 1024 * 1024
_TRANSITIONS = {
    None: {"intent"},
    "intent": {"protected", "aborted"},
    "protected": {"migrating"},
    "migrating": {"committed_pending_verify"},
    "committed_pending_verify": {"verified"},
    "verified": set(),
    "aborted": set(),
}
_TERMINAL_PHASES = frozenset({"verified", "aborted"})

__all__ = [
    "PROTECTION_NOTICE",
    "UpgradeProtectionError",
    "UpgradeProtectionSpace",
    "UpgradeProtectionResult",
    "UpgradeProtectionPreflight",
    "UpgradeOperation",
    "UpgradeResolution",
    "ProtectionPackageVerification",
    "prepare_upgrade_protection",
    "verify_protection_point",
    "begin_upgrade_operation",
    "complete_upgrade_protection",
    "preflight_restore_upgrade_same_group",
    "resolve_upgrade_protection",
    "verify_and_mark_migrating",
    "record_committed_pending",
    "verify_committed_and_mark_verified",
]


class UpgradeProtectionError(LocalError):
    """Fail-closed upgrade protection refusal."""

    code = "LOCAL_UPGRADE_PROTECTION_FAILED"
    status_code = 503
    message = "升级前保护未完成，已停止迁移"

    def __init__(
        self,
        code: str | None = None,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message or self.message, details=details)
        if code is not None:
            self.code = code


@dataclass(frozen=True)
class UpgradeProtectionSpace:
    source_backup_bytes: int
    resource_count: int
    resource_bytes: int
    estimated_manifest_bytes: int
    estimated_jsonl_bytes: int
    estimated_payload_bytes: int
    estimated_package_bytes: int
    estimated_capture_scratch_bytes: int
    estimated_verify_scratch_bytes: int
    estimated_peak_bytes: int
    maintenance_reserve_bytes: int
    required_free_bytes: int
    available_free_bytes: int

    def as_dict(self) -> dict[str, int]:
        return {
            "source_backup_bytes": self.source_backup_bytes,
            "resource_count": self.resource_count,
            "resource_bytes": self.resource_bytes,
            "estimated_manifest_bytes": self.estimated_manifest_bytes,
            "estimated_jsonl_bytes": self.estimated_jsonl_bytes,
            "estimated_payload_bytes": self.estimated_payload_bytes,
            "estimated_package_bytes": self.estimated_package_bytes,
            "estimated_capture_scratch_bytes": self.estimated_capture_scratch_bytes,
            "estimated_verify_scratch_bytes": self.estimated_verify_scratch_bytes,
            "estimated_peak_bytes": self.estimated_peak_bytes,
            "maintenance_reserve_bytes": self.maintenance_reserve_bytes,
            "required_free_bytes": self.required_free_bytes,
            "available_free_bytes": self.available_free_bytes,
        }


@dataclass(frozen=True)
class UpgradeProtectionResult:
    operation_id: str
    operation_dir: Path
    package_path: Path
    operation_relative_path: str
    package_relative_path: str
    pre_d2_backup_path: Path
    pre_d2_backup_relative_path: str
    pre_d2_manifest_path: Path
    pre_d2_manifest_relative_path: str
    package_bytes: int
    package_sha256: str
    snapshot_id: str
    source_revision: str
    target_revision: str
    source_bytes: int
    source_sha256: str
    source_schema_sha256: str
    source_digest: str
    resource_count: int
    resource_bytes: int
    resource_manifest_sha256: str
    manifest: dict[str, Any]
    app_version: str
    source_identity: dict[str, Any]
    space: UpgradeProtectionSpace
    verified: bool = True
    retained: bool = True


@dataclass(frozen=True)
class UpgradeProtectionPreflight:
    operation_id: str
    operation_relative_path: str
    package_relative_path: str
    source_revision: str
    target_revision: str
    app_version: str
    source_identity: dict[str, Any]
    notice: str
    source_backup_bytes_upper: int
    resource_count_upper: int
    resource_bytes_upper: int
    estimated_peak_bytes: int
    migration_growth_reserve_bytes: int
    required_free_bytes: int
    available_free_bytes: int
    same_volume: bool
    root_binding: str
    group_binding: str

    def notice_payload(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "operation_relative_path": self.operation_relative_path,
            "package_relative_path": self.package_relative_path,
            "source_revision": self.source_revision,
            "target_revision": self.target_revision,
            "app_version": self.app_version,
            "source_identity": dict(self.source_identity),
            "notice": self.notice,
            "source_backup_bytes_upper": self.source_backup_bytes_upper,
            "resource_count_upper": self.resource_count_upper,
            "resource_bytes_upper": self.resource_bytes_upper,
            "estimated_peak_bytes": self.estimated_peak_bytes,
            "migration_growth_reserve_bytes": self.migration_growth_reserve_bytes,
            "required_free_bytes": self.required_free_bytes,
            "available_free_bytes": self.available_free_bytes,
            "same_volume": self.same_volume,
        }

    def as_dict(self) -> dict[str, Any]:
        return self.notice_payload()


@dataclass(frozen=True)
class UpgradeOperation:
    operation_id: str
    operation_dir: Path
    source_revision: str
    target_revision: str
    app_version: str
    source_identity: dict[str, Any]
    root_binding: str
    group_binding: str
    preflight: UpgradeProtectionPreflight
    intent_state: dict[str, Any]


@dataclass(frozen=True)
class UpgradeResolution:
    action: str
    operation_dir: Path | None = None
    backup_path: Path | None = None
    guard: Any | None = None
    state: dict[str, Any] | None = None
    chain: tuple[dict[str, Any], ...] = ()

    @property
    def has_pending_state(self) -> bool:
        return self.action in {
            "resume_protected",
            "resume_migrating_old",
            "verified_current",
        }


def _absolute(path: str | Path, label: str) -> Path:
    raw = Path(path)
    if not raw.is_absolute():
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", f"{label}必须是绝对路径"
        )
    return Path(os.path.abspath(str(raw)))


def _reject_reparse_chain(path: Path) -> None:
    current = path
    while True:
        try:
            if credentials._is_reparse_point(current):  # noqa: SLF001
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_PATH_UNSAFE",
                    "路径及其祖先不得包含重解析点或链接",
                )
        except LocalValidationError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_PATH_UNSAFE",
                "路径属性无法核验，已停止升级前保护",
            ) from exc
        parent = current.parent
        if parent == current:
            break
        current = parent


def _sid_text(sid_ptr) -> str:  # noqa: ANN001
    text = ctypes.c_wchar_p()
    if isinstance(sid_ptr, int):
        sid_ptr = ctypes.c_void_p(sid_ptr)
    if not credentials._advapi32.ConvertSidToStringSidW(  # noqa: SLF001
        sid_ptr, ctypes.byref(text)
    ):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_ACL_UNVERIFIED", "无法读取路径安全标识"
        )
    try:
        return text.value
    finally:
        credentials._kernel32.LocalFree(  # noqa: SLF001
            ctypes.cast(text, ctypes.c_void_p)
        )


def _validate_safe_handle_dacl(handle, owner_sid: str, label: str) -> None:  # noqa: ANN001
    """Existing path safety check: only SYSTEM/Administrators/current user.

    The existing path's protected bit is recorded but not rewritten; new
    operation paths use the stricter credentials validator directly.
    """
    owner_ptr = ctypes.c_void_p()
    group_ptr = ctypes.c_void_p()
    dacl_ptr = ctypes.c_void_p()
    sacl_ptr = ctypes.c_void_p()
    sd_ptr = ctypes.c_void_p()
    result = credentials._advapi32.GetSecurityInfo(  # noqa: SLF001
        handle,
        1,
        credentials.OWNER_SECURITY_INFORMATION
        | credentials.DACL_SECURITY_INFORMATION,
        ctypes.byref(owner_ptr),
        ctypes.byref(group_ptr),
        ctypes.byref(dacl_ptr),
        ctypes.byref(sacl_ptr),
        ctypes.byref(sd_ptr),
    )
    if result != 0:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_ACL_UNVERIFIED",
            f"{label}安全信息无法核验",
            details={"error": int(result)},
        )
    try:
        owner = _sid_text(owner_ptr)
        if owner not in {owner_sid, _SID_SYSTEM, _SID_ADMINISTRATORS}:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_ACL_UNVERIFIED",
                f"{label}所有者不是当前用户或系统维护主体",
            )
        present = wtypes.BOOL(False)
        dacl = ctypes.c_void_p()
        defaulted = wtypes.BOOL(False)
        if not credentials._advapi32.GetSecurityDescriptorDacl(  # noqa: SLF001
            sd_ptr,
            ctypes.byref(present),
            ctypes.byref(dacl),
            ctypes.byref(defaulted),
        ):
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_ACL_UNVERIFIED", f"{label} DACL 无法读取"
            )
        if not present.value or not dacl.value:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_ACL_UNVERIFIED", f"{label}缺少 DACL"
            )
        acl = credentials._ACL.from_address(dacl.value)  # noqa: SLF001
        ace_base = dacl.value + ctypes.sizeof(credentials._ACL)  # noqa: SLF001
        end = dacl.value + acl.AclSize
        found_user = False
        found_system = False
        for _ in range(acl.AceCount):
            if ace_base + ctypes.sizeof(credentials._ACE_HEADER) > end:  # noqa: SLF001
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_ACL_UNVERIFIED", f"{label} DACL 越界"
                )
            ace = credentials._ACE_HEADER.from_address(ace_base)  # noqa: SLF001
            if ace.AceSize < 8 or ace_base + ace.AceSize > end:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_ACL_UNVERIFIED", f"{label} DACL 项越界"
                )
            if ace.AceType != credentials.ACCESS_ALLOWED_ACE_TYPE:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_ACL_UNVERIFIED",
                    f"{label} DACL 含非允许类型项",
                )
            sid = _sid_text(ace_base + 8)
            if sid == _SID_SYSTEM:
                found_system = True
            elif sid == owner_sid:
                found_user = True
            elif sid == _SID_OWNER_RIGHTS and owner == owner_sid:
                # OWNER RIGHTS is the Windows pseudo-SID bound to the owner.
                found_user = True
            elif sid != _SID_ADMINISTRATORS:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_ACL_UNVERIFIED",
                    f"{label}对普通其他用户或组开放访问",
                )
            ace_base += ace.AceSize
        if not found_user or not found_system:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_ACL_UNVERIFIED",
                f"{label} DACL 缺少当前用户或 SYSTEM",
            )
    finally:
        if sd_ptr.value:
            credentials._kernel32.LocalFree(sd_ptr)  # noqa: SLF001


def _open_safe_existing_dir(path: Path, owner_sid: str, label: str) -> Any:
    try:
        handle = backup_fs._open_directory(path)  # noqa: SLF001
    except backup_fs.BackupPathError as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE",
            f"{label}路径身份无法核验",
            details={"reason": exc.code},
        ) from exc
    try:
        _validate_safe_handle_dacl(handle, owner_sid, label)
    except BaseException:
        credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
        raise
    return handle


def _validate_safe_file_lease(lease: backup_fs.FileLease, owner_sid: str, label: str) -> tuple[int, int, int, int]:
    if lease.handle is None or lease.identity is None:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", f"{label}文件句柄无法核验"
        )
    _validate_safe_handle_dacl(lease.handle, owner_sid, label)
    return tuple(int(value) for value in lease.identity)  # type: ignore[return-value]


def _lstat_identity(path: Path) -> tuple[int, int, int, int]:
    try:
        info = os.lstat(backup_fs.extended(path))
    except OSError as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "路径无法核验"
        ) from exc
    if getattr(info, "st_file_attributes", 0) & _REPARSE:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "文件不得是重解析点或链接"
        )
    if not os.path.isfile(backup_fs.extended(path)):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "路径不是普通文件"
        )
    return (
        int(info.st_dev),
        int(info.st_ino),
        int(info.st_size),
        int(info.st_mtime_ns),
    )


def _lease_identity(lease: backup_fs.FileLease) -> tuple[int, int, int, int]:
    if lease.identity is None:
        raise backup_fs.BackupPathError(
            "BACKUP_PATH_INVALID", "文件身份无法校验"
        )
    values = tuple(int(value) for value in lease.identity)
    return (values[0], values[1], values[2], values[3])


def _hash_lease(lease: backup_fs.FileLease, cancel: threading.Event) -> str:
    hasher = hashlib.sha256()
    total = 0
    while True:
        if cancel.is_set():
            raise backup_barrier.SnapshotCancelled("升级前保护已取消")
        chunk = lease.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        hasher.update(chunk)
    if total != lease.size:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_SOURCE_CHANGED", "文件在读取期间大小发生变化"
        )
    return hasher.hexdigest()


def _check_file_unchanged(
    path: Path,
    *,
    owner_sid: str,
    expected_identity: tuple[int, int, int, int],
    expected_sha256: str,
    label: str,
    cancel: threading.Event,
) -> None:
    try:
        with backup_fs.FileLease(path) as lease:
            _validate_safe_file_lease(lease, owner_sid, label)
            if _lease_identity(lease) != expected_identity:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_CHANGED",
                    f"{label}文件身份发生变化",
                )
            digest = _hash_lease(lease, cancel)
            if digest != expected_sha256:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_CHANGED",
                    f"{label}摘要发生变化",
                )
    except backup_fs.BackupPathError as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE",
            f"{label}文件无法核验",
            details={"reason": exc.code},
        ) from exc
    if _lstat_identity(path) != expected_identity:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_SOURCE_CHANGED", f"{label}路径在复核后发生变化"
        )


def _validate_pre_d2_manifest(raw: bytes, *, source_revision: str, stamp: str, digest: str) -> None:
    try:
        value = backup_validate.parse_manifest_json(raw)
    except backup_validate.BackupValidationError as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PRE_D2_MANIFEST_INVALID",
            "既有 pre-D2 备份清单不合法",
        ) from exc
    if not isinstance(value, dict) or set(value) != {"version", "utc", "sha256"}:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PRE_D2_MANIFEST_INVALID",
            "既有 pre-D2 备份清单字段不合法",
        )
    if (
        value.get("version") != source_revision
        or value.get("utc") != stamp
        or not isinstance(value.get("sha256"), str)
        or value.get("sha256") != digest
    ):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PRE_D2_MANIFEST_INVALID",
            "既有 pre-D2 备份清单与源库不一致",
        )


def _check_known_old_head(source_revision: str) -> str:
    if (
        not isinstance(source_revision, str)
        or not source_revision
        or len(source_revision) > 128
        or "\x00" in source_revision
    ):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_SOURCE_REVISION_INVALID", "源数据库版本标识不合法"
        )
    try:
        known = {
            revision.revision
            for revision in ScriptDirectory.from_config(alembic_config()).walk_revisions()
        }
        target = head_revision()
    except Exception as exc:  # noqa: BLE001 - migration graph refusal
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_TARGET_HEAD_INVALID", "无法确认唯一升级目标头"
        ) from exc
    if source_revision not in known:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_SOURCE_REVISION_INVALID", "源数据库版本未知"
        )
    if not isinstance(target, str) or not target:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_TARGET_HEAD_INVALID", "升级目标头缺失"
        )
    if source_revision == target:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_NOT_OLD_HEAD", "当前库已是目标版本，不走旧头保护路径"
        )
    return target


def _normalise_app_version(runtime: Any, app_version: str | None) -> str:
    value = app_version
    if value is None:
        value = getattr(runtime, "app_version", None)
    if not value:
        from app.local.prompt_package import PACKAGED_CLIENT_VERSION

        value = PACKAGED_CLIENT_VERSION
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or "\x00" in value
    ):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_MANIFEST_INVALID", "保护包程序版本身份不合法"
        )
    return value


def _normalise_source_identity(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_MANIFEST_INVALID", "保护包来源身份不合法"
        )
    result = dict(value)
    if len(result) > 32:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_MANIFEST_INVALID", "保护包来源身份字段过多"
        )
    for key, item in result.items():
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 64
            or "\x00" in key
        ):
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_MANIFEST_INVALID", "保护包来源身份键不合法"
            )
        if type(item) is bool or type(item) is int:
            continue
        if (
            not isinstance(item, str)
            or len(item) > 256
            or "\x00" in item
        ):
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_MANIFEST_INVALID", "保护包来源身份值不合法"
            )
    return result


def _immutable_uri(db_path: Path) -> str:
    return "file:" + quote(
        str(backup_fs.extended(db_path)), safe=""
    ) + "?mode=ro&immutable=1"


def _connect_immutable(db_path: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(_immutable_uri(db_path), uri=True)
        connection.execute("PRAGMA query_only=ON")
        return connection
    except sqlite3.Error as exc:
        raise backup_validate.BackupValidationError(
            "BACKUP_DB_UNREADABLE", "备份数据库无法读取"
        ) from exc


def _preflight_expected_resources(
    db_path: Path,
    data_root: Path,
    *,
    owner_sid: str,
    volume: int,
    cancel: threading.Event,
) -> tuple[list[dict[str, Any]], dict[str, tuple[int, int, int, int]]]:
    """Read-only immutable preflight: registered paths, hashes and identities."""
    connection = _connect_immutable(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        rows: list[tuple[Any, Any, Any]] = []
        if "local_observation_assets" in tables:
            if "local_observation_asset_derivatives" in tables:
                sql = """
                    SELECT relative_path, content_hash, byte_size
                      FROM local_observation_assets
                    UNION ALL
                    SELECT relative_path, content_hash, NULL
                      FROM local_observation_asset_derivatives
                """
            else:
                sql = """
                    SELECT relative_path, content_hash, byte_size
                      FROM local_observation_assets
                """
            rows.extend(connection.execute(sql).fetchall())
        if "local_listening_assets" in tables:
            rows.extend(
                connection.execute(
                    "SELECT relative_path, content_hash, byte_size "
                    "FROM local_listening_assets"
                ).fetchall()
            )
    except sqlite3.Error as exc:
        raise backup_validate.BackupValidationError(
            "BACKUP_DB_LOGICAL_INVALID", "备份数据库受管资源登记无法读取"
        ) from exc
    finally:
        connection.close()

    parsed: list[tuple[str, str, int | None]] = []
    seen: set[str] = set()
    folded_seen: set[str] = set()
    prefixes: set[str] = set()
    for raw_path, raw_hash, raw_size in rows:
        try:
            relative = backup_validate.safe_relative_path(raw_path)
        except backup_validate.BackupValidationError:
            raise
        if not isinstance(raw_hash, str) or not _HEX64.fullmatch(raw_hash):
            raise backup_validate.BackupValidationError(
                "BACKUP_DB_RESOURCE_HASH", "备份数据库资源摘要不合法"
            )
        if raw_size is not None and (
            type(raw_size) is not int or raw_size < 0
        ):
            raise backup_validate.BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "备份数据库资源大小登记不合法"
            )
        folded = relative.casefold()
        if relative in seen or folded in folded_seen:
            raise backup_validate.BackupValidationError(
                "BACKUP_DB_RESOURCE_DUPLICATE", "备份数据库资源路径重复"
            )
        parts = relative.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            if prefix in seen:
                raise backup_validate.BackupValidationError(
                    "BACKUP_DB_RESOURCE_DUPLICATE", "备份数据库资源路径冲突"
                )
            prefixes.add(prefix)
        if relative in prefixes:
            raise backup_validate.BackupValidationError(
                "BACKUP_DB_RESOURCE_DUPLICATE", "备份数据库资源路径冲突"
            )
        seen.add(relative)
        folded_seen.add(folded)
        parsed.append((relative, raw_hash, raw_size))

    parsed.sort(key=lambda item: item[0])
    stats: list[dict[str, Any]] = []
    identities: dict[str, tuple[int, int, int, int]] = {}
    total_bytes = 0
    for relative, expected_hash, db_bytes in parsed:
        if cancel.is_set():
            raise backup_barrier.SnapshotCancelled("升级前保护已取消")
        source = data_root.joinpath(*PurePosixPath(relative).parts)
        try:
            with backup_fs.FileLease(source) as lease:
                identity = _validate_safe_file_lease(
                    lease, owner_sid, "受管资源"
                )
                if identity[0] != volume:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_NOT_SAME_VOLUME",
                        "受管资源不在数据根同一卷",
                    )
                size = lease.size
        except backup_fs.BackupPathError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_RESOURCE_INVALID",
                "受管资源无法核验",
                details={"path": relative, "reason": exc.code},
            ) from exc
        if size > backup_format.MAX_RESOURCE_BYTES:
            raise backup_format.BackupFormatError(
                "BACKUP_RESOURCE_TOO_LARGE", "备份资源超过单资源上限"
            )
        if db_bytes is not None and db_bytes != size:
            raise backup_validate.BackupValidationError(
                "BACKUP_DB_LOGICAL_INVALID", "受管资源大小与数据库登记不一致"
            )
        if _lstat_identity(source) != identity:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_SOURCE_CHANGED", "受管资源预检身份发生变化"
            )
        total_bytes += size
        if total_bytes > backup_format.MAX_EXPANDED_BYTES:
            raise backup_format.BackupFormatError(
                "BACKUP_SIZE_INVALID", "备份资源展开体积超过上限"
            )
        stats.append(
            {
                "path": relative,
                "sha256": expected_hash,
                "bytes": size,
                "identity": identity,
            }
        )
        identities[relative] = identity
    if len(stats) > backup_format.MAX_MEMBERS:
        raise backup_format.BackupFormatError(
            "BACKUP_SIZE_INVALID", "备份资源数量超过上限"
        )
    return stats, identities


def _estimate_space(
    source_bytes: int,
    resource_count: int,
    resource_bytes: int,
    available_free: int,
) -> UpgradeProtectionSpace:
    if source_bytes > backup_format.MAX_DATABASE_BYTES:
        raise backup_format.BackupFormatError(
            "BACKUP_DB_TOO_LARGE", "备份数据库超过大小上限"
        )
    manifest_upper = min(
        backup_format.MAX_MANIFEST_BYTES,
        _MANIFEST_PREFIX_BUDGET + resource_count * _MANIFEST_ENTRY_BUDGET,
    )
    jsonl_upper = min(
        backup_format.MAX_MANIFEST_BYTES,
        1024 + resource_count * _MANIFEST_ENTRY_BUDGET,
    )
    zip_overhead = _ZIP_OVERHEAD_FIXED + (resource_count + 2) * _ZIP_MEMBER_OVERHEAD_BUDGET
    payload_upper = (
        source_bytes + resource_bytes + manifest_upper + zip_overhead
    )
    if payload_upper > backup_format.MAX_TOTAL_BYTES:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PACKAGE_TOO_LARGE", "完整保护包超过格式总大小上限"
        )
    package_upper = payload_upper + backup_format.HEADER_LEN
    capture_scratch = (
        source_bytes
        + resource_bytes
        + jsonl_upper
        + manifest_upper
        + payload_upper
        + package_upper
    )
    verify_scratch = (
        payload_upper
        + 2 * source_bytes
        + resource_bytes
        + manifest_upper
        + _SCHEMA_SCRATCH_BOUND_BYTES
    )
    peak = capture_scratch + verify_scratch
    required = peak + _MAINTENANCE_RESERVE_BYTES
    space = UpgradeProtectionSpace(
        source_backup_bytes=source_bytes,
        resource_count=resource_count,
        resource_bytes=resource_bytes,
        estimated_manifest_bytes=manifest_upper,
        estimated_jsonl_bytes=jsonl_upper,
        estimated_payload_bytes=payload_upper,
        estimated_package_bytes=package_upper,
        estimated_capture_scratch_bytes=capture_scratch,
        estimated_verify_scratch_bytes=verify_scratch,
        estimated_peak_bytes=peak,
        maintenance_reserve_bytes=_MAINTENANCE_RESERVE_BYTES,
        required_free_bytes=required,
        available_free_bytes=available_free,
    )
    if available_free < required:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_SPACE_INSUFFICIENT",
            "本机保护所需空间不足，已停止升级前迁移",
            details=space.as_dict(),
        )
    return space


def _copy_backup_to_stage(
    backup_path: Path,
    staged_path: Path,
    work: backup_fs.PrivateWorkArea,
    *,
    expected_identity: tuple[int, int, int, int],
    expected_sha256: str,
    owner_sid: str,
    cancel: threading.Event,
    volume: int,
) -> tuple[tuple[int, int, int, int], str]:
    try:
        with backup_fs.FileLease(backup_path) as lease:
            identity = _validate_safe_file_lease(lease, owner_sid, "pre-D2 备份")
            if identity != expected_identity or identity[0] != volume:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_CHANGED",
                    "pre-D2 备份身份在复制前发生变化",
                )
            hasher = hashlib.sha256()
            total = 0
            fd = work.create_file(staged_path)
            with os.fdopen(fd, "wb") as out:
                while True:
                    if cancel.is_set():
                        raise backup_barrier.SnapshotCancelled("升级前保护已取消")
                    chunk = lease.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    hasher.update(chunk)
                    out.write(chunk)
                if total != lease.size:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_SOURCE_CHANGED",
                        "pre-D2 备份复制长度不一致",
                    )
                out.flush()
                os.fsync(out.fileno())
            digest = hasher.hexdigest()
            if total != identity[2] or digest != expected_sha256:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_CHANGED",
                    "pre-D2 备份复制摘要不一致",
                )
    except backup_fs.BackupPathError as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE",
            "pre-D2 备份文件无法核验",
            details={"reason": exc.code},
        ) from exc
    if _lstat_identity(backup_path) != expected_identity:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_SOURCE_CHANGED",
            "pre-D2 备份在复制后身份发生变化",
        )
    staged_identity = _lstat_identity(staged_path)
    with backup_fs.FileLease(staged_path) as staged_lease:
        staged_digest = _hash_lease(staged_lease, cancel)
        if staged_digest != expected_sha256 or staged_lease.size != identity[2]:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_SOURCE_CHANGED",
                "隔离 pre-D2 副本摘要不一致",
            )
    return staged_identity, staged_digest


def _publish_no_replace(
    staging: Path,
    target: Path,
    *,
    expected_identity: tuple[int, int, int, int],
) -> None:
    if os.path.lexists(backup_fs.extended(target)):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_TARGET_EXISTS", "保护包目标已存在，拒绝覆盖"
        )
    try:
        os.link(backup_fs.extended(staging), backup_fs.extended(target))
    except FileExistsError as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_TARGET_EXISTS", "保护包目标已存在，拒绝覆盖"
        ) from exc
    except OSError as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PUBLISH_FAILED",
            "保护包无法独占发布",
            details={"error": getattr(exc, "winerror", None) or exc.errno},
        ) from exc
    if _lstat_identity(target) != expected_identity:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PUBLISH_FAILED", "保护包发布后文件身份不一致"
        )


def _quarantine_unverified_package(
    package_path: Path, expected_identity: tuple[int, int, int, int]
) -> Path | None:
    try:
        if not os.path.lexists(backup_fs.extended(package_path)):
            return None
        if _lstat_identity(package_path)[:3] != expected_identity[:3]:
            return None
        for _ in range(8):
            target = package_path.with_name(
                f"{package_path.name}.failed-{secrets.token_hex(4)}"
            )
            if os.path.lexists(backup_fs.extended(target)):
                continue
            try:
                os.rename(
                    backup_fs.extended(package_path),
                    backup_fs.extended(target),
                )
                return target
            except FileExistsError:
                continue
        return None
    except (OSError, LocalError, LocalValidationError):
        return None


def _emit(
    progress: Callable[[SnapshotProgress], None] | None,
    stage: str,
    message: str,
    done: int = 1,
    total: int = 1,
) -> None:
    if progress is not None:
        progress(SnapshotProgress(stage, done, total, message))


def prepare_upgrade_protection(
    runtime: Any,
    backup_path: str | Path,
    *,
    source_revision: str,
    operation_id: str | None = None,
    app_version: str | None = None,
    source_identity: Mapping[str, Any] | None = None,
    guard: Any | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[[SnapshotProgress], None] | None = None,
    _existing_operation_dir: Path | None = None,
) -> UpgradeProtectionResult:
    """Create, verify and publish one plaintext old-head protection point.

    This call performs no migration, opens no live runtime engine and never
    modifies the existing pre-D2 files or directory ACLs.  The caller holds
    the runtime root lock (G2-03 startup integration).
    """
    cancel_event = cancel if cancel is not None else threading.Event()
    target_revision = _check_known_old_head(source_revision)
    app_version_value = _normalise_app_version(runtime, app_version)
    source_identity_value = _normalise_source_identity(source_identity)
    if operation_id is None:
        operation_id = secrets.token_hex(16)
    if not isinstance(operation_id, str) or not _OPERATION_ID.fullmatch(operation_id):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_OPERATION_INVALID", "升级保护操作标识不合法"
        )

    data_root = _absolute(runtime.data_dir, "数据根")
    if not data_root.is_dir():
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "数据根不存在或不是目录"
        )
    _reject_reparse_chain(data_root)
    backup_dir = data_root / MIGRATION_BACKUP_DIR
    if not backup_dir.is_dir():
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "migration-backups 目录不存在"
        )
    _reject_reparse_chain(backup_dir)
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    data_handle = _open_safe_existing_dir(data_root, owner_sid, "数据根")
    backup_dir_handle = None
    try:
        backup_dir_handle = _open_safe_existing_dir(
            backup_dir, owner_sid, "迁移备份目录"
        )
        data_stat = os.stat(backup_fs.extended(data_root))
        backup_stat = os.stat(backup_fs.extended(backup_dir))
        volume = int(data_stat.st_dev)
        if int(backup_stat.st_dev) != volume:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_NOT_SAME_VOLUME", "保护目录必须与数据根同卷"
            )

        backup_file = _absolute(backup_path, "pre-D2 备份")
        if os.path.normcase(str(backup_file.parent)) != os.path.normcase(str(backup_dir)):
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_SOURCE_PATH_UNSAFE",
                "pre-D2 备份必须保留在 migration-backups 根目录",
            )
        match = _BACKUP_NAME.fullmatch(backup_file.name)
        if match is None:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_SOURCE_PATH_UNSAFE",
                "pre-D2 备份命名不符合既有约束",
            )
        stamp, _token = match.groups()
        manifest_path = backup_file.with_suffix(".manifest.json")
        if not os.path.isfile(backup_fs.extended(manifest_path)):
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_SOURCE_MISSING", "pre-D2 备份清单不存在"
            )
        _reject_reparse_chain(manifest_path)

        try:
            with backup_fs.FileLease(backup_file) as lease:
                backup_identity = _validate_safe_file_lease(
                    lease, owner_sid, "pre-D2 备份"
                )
                if backup_identity[0] != volume:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_NOT_SAME_VOLUME",
                        "pre-D2 备份不在数据根同一卷",
                    )
                if lease.size > backup_format.MAX_DATABASE_BYTES:
                    raise backup_format.BackupFormatError(
                        "BACKUP_DB_TOO_LARGE", "备份数据库超过大小上限"
                    )
                backup_sha256 = _hash_lease(lease, cancel_event)
                if _lease_identity(lease) != backup_identity:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_SOURCE_CHANGED",
                        "pre-D2 备份在摘要读取期间发生变化",
                    )
            if _lstat_identity(backup_file) != backup_identity:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_CHANGED",
                    "pre-D2 备份路径身份发生变化",
                )
        except backup_fs.BackupPathError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_PATH_UNSAFE",
                "pre-D2 备份文件无法核验",
                details={"reason": exc.code},
            ) from exc

        try:
            with backup_fs.FileLease(manifest_path) as manifest_lease:
                manifest_identity = _validate_safe_file_lease(
                    manifest_lease, owner_sid, "pre-D2 备份清单"
                )
                if manifest_identity[0] != volume:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_NOT_SAME_VOLUME",
                        "pre-D2 备份清单不在数据根同一卷",
                    )
                if manifest_lease.size > _PRE_D2_MANIFEST_LIMIT:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_PRE_D2_MANIFEST_INVALID",
                        "pre-D2 备份清单过大",
                    )
                chunks: list[bytes] = []
                remaining = manifest_lease.size
                while remaining > 0:
                    chunk = manifest_lease.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise UpgradeProtectionError(
                            "UPGRADE_PROTECTION_SOURCE_CHANGED",
                            "pre-D2 备份清单读取提前结束",
                        )
                    chunks.append(chunk)
                    remaining -= len(chunk)
                manifest_bytes = b"".join(chunks)
                if _lease_identity(manifest_lease) != manifest_identity:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_SOURCE_CHANGED",
                        "pre-D2 备份清单读取期间发生变化",
                    )
        except backup_fs.BackupPathError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_PATH_UNSAFE",
                "pre-D2 备份清单无法核验",
                details={"reason": exc.code},
            ) from exc
        if _lstat_identity(manifest_path) != manifest_identity:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_SOURCE_CHANGED",
                "pre-D2 备份清单路径身份发生变化",
            )
        _validate_pre_d2_manifest(
            manifest_bytes,
            source_revision=source_revision,
            stamp=stamp,
            digest=backup_sha256,
        )

        preflight_stats, expected_identities = _preflight_expected_resources(
            backup_file,
            data_root,
            owner_sid=owner_sid,
            volume=volume,
            cancel=cancel_event,
        )
        resource_count = len(preflight_stats)
        resource_bytes = sum(int(item["bytes"]) for item in preflight_stats)
        try:
            available_free = int(shutil.disk_usage(data_root).free)
        except OSError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_SPACE_UNVERIFIED", "无法测量同卷可用空间"
            ) from exc
        space = _estimate_space(
            int(backup_identity[2]), resource_count, resource_bytes, available_free
        )
        _emit(progress, "preflight", "升级前保护预检完成")

        operation_dir = backup_dir / operation_id
        existing_operation = (
            _existing_operation_dir is not None
            and os.path.normcase(str(_existing_operation_dir))
            == os.path.normcase(str(operation_dir))
        )
        if _existing_operation_dir is not None and not existing_operation:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_TARGET_EXISTS", "既有操作目录与操作标识不一致"
            )
        if existing_operation:
            if not operation_dir.is_dir() or operation_dir.is_symlink():
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_PATH_UNSAFE", "既有操作目录不可用"
                )
        else:
            if os.path.lexists(backup_fs.extended(operation_dir)):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_TARGET_EXISTS", "操作目录已存在，拒绝复用"
                )
        parent_guard = backup_fs.DirectoryGuard(backup_dir)
        parent_guard.__enter__()
        op_handle = None
        work: backup_fs.PrivateWorkArea | None = None
        work_closed = False
        published_package: Path | None = None
        final_identity: tuple[int, int, int, int] | None = None
        success = False
        try:
            if not existing_operation:
                sa = credentials._make_security_attributes(owner_sid)  # noqa: SLF001
                try:
                    created = credentials._kernel32.CreateDirectoryW(  # noqa: SLF001
                        backup_fs.extended(operation_dir), ctypes.byref(sa)
                    )
                    create_error = ctypes.get_last_error()
                finally:
                    credentials._free_sa(sa)  # noqa: SLF001
                if not created:
                    if create_error == 183:
                        raise UpgradeProtectionError(
                            "UPGRADE_PROTECTION_TARGET_EXISTS",
                            "操作目录已存在，拒绝复用",
                        )
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_PATH_UNSAFE",
                        "无法创建受限升级保护操作目录",
                        details={"error": int(create_error)},
                    )
            try:
                op_handle = credentials._open_managed_dir(  # noqa: SLF001
                    operation_dir, owner_sid
                )
            except (LocalError, LocalValidationError) as exc:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_ACL_UNVERIFIED",
                    "新操作目录权限无法核验",
                ) from exc

            work = backup_fs.PrivateWorkArea(
                operation_dir, "work", managed_root=False
            )
            work.__enter__()
            source_dir = work.subdir("source")
            staged_db = source_dir / "kindergarten.db"
            staged_identity, staged_digest = _copy_backup_to_stage(
                backup_file,
                staged_db,
                work,
                expected_identity=backup_identity,
                expected_sha256=backup_sha256,
                owner_sid=owner_sid,
                cancel=cancel_event,
                volume=volume,
            )
            _emit(progress, "source", "已复制并复核 pre-D2 隔离数据库")

            schema_dir = work.subdir("schema")
            facts = backup_validate.inspect_protection_source_database(
                staged_db, scratch_dir=schema_dir
            )
            if (
                facts["source_revision"] != source_revision
                or facts["source_bytes"] != backup_identity[2]
                or facts["source_sha256"] != backup_sha256
                or facts["source_sha256"] != staged_digest
            ):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_MISMATCH",
                    "隔离数据库头、长度或摘要与 pre-D2 备份不一致",
                )
            if _lstat_identity(staged_db) != staged_identity:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_CHANGED",
                    "隔离数据库文件身份发生变化",
                )
            connection = _connect_immutable(staged_db)
            try:
                source_schema = d1_digest.capture_schema(connection)
                source_digest = d1_digest.digest(connection, source_schema)
                if d1_digest.single_revision(connection) != source_revision:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_SOURCE_MISMATCH",
                        "隔离数据库唯一头与预期不一致",
                    )
            finally:
                connection.close()
            if guard is not None:
                if (
                    getattr(guard, "source_revision", None) != source_revision
                    or getattr(guard, "schema", None) != source_schema
                    or getattr(guard, "expected_digest", None) != source_digest
                ):
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_GUARD_MISMATCH",
                        "隔离数据库与升级守卫不是同一已核来源",
                    )
            schema_sha256 = hashlib.sha256(
                json.dumps(
                    {key: list(value) for key, value in sorted(source_schema.items())},
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()

            resource_entries = list(
                backup_validate.iter_registered_resources(staged_db)
            )
            expected_paths = [item["path"] for item in preflight_stats]
            if [entry["path"] for entry in resource_entries] != expected_paths:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_RESOURCE_DRIFT",
                    "隔离数据库登记资源与预检不一致",
                )
            for entry, preflight in zip(resource_entries, preflight_stats):
                if (
                    entry.get("sha256") != preflight["sha256"]
                    or (
                        entry.get("byte_size") is not None
                        and entry.get("byte_size") != preflight["bytes"]
                    )
                ):
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_RESOURCE_DRIFT",
                        "隔离数据库资源登记与预检不一致",
                    )
            resources_root = work.subdir("resources")
            observed_identities: dict[str, tuple[int, int, int, int]] = {}
            service = SnapshotService(
                runtime,
                app_version=app_version_value,
                source_identity=source_identity_value,
            )
            copied_count, copied_bytes = service._copy_resources(  # noqa: SLF001
                staged_db,
                resources_root,
                work.path / "resources.jsonl",
                work,
                cancel_event,
                progress,
                source_root=data_root,
                expected_identities=expected_identities,
                resource_entries=resource_entries,
                observed_identities=observed_identities,
            )
            if (
                copied_count != resource_count
                or copied_bytes != resource_bytes
                or observed_identities != expected_identities
            ):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_RESOURCE_DRIFT",
                    "受管资源复制计数或身份与预检不一致",
                )
            _emit(progress, "resources", "全部受管登记资源已复制并核对")

            staged_package: StagedProtectionPackage = service.write_protection_package(
                work=work,
                verification_root=operation_dir,
                source_db_path=staged_db,
                source_facts=facts,
                resources_root=resources_root,
                resources_jsonl=work.path / "resources.jsonl",
                resource_count=copied_count,
                resource_bytes=copied_bytes,
                cancel=cancel_event,
                progress=progress,
            )
            if (
                staged_package.source_revision != source_revision
                or staged_package.source_bytes != backup_identity[2]
                or staged_package.source_sha256 != backup_sha256
            ):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_MISMATCH",
                    "暂存保护包源信息不一致",
                )
            package_path = operation_dir / PACKAGE_FILENAME
            staging_identity = _lstat_identity(staged_package.path)
            with backup_fs.FileLease(staged_package.path) as lease:
                if _lease_identity(lease) != staging_identity:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_SOURCE_CHANGED",
                        "暂存保护包身份不一致",
                    )
            try:
                handle = credentials._open_verified_file(  # noqa: SLF001
                    staged_package.path, owner_sid, "升级前完整保护包暂存文件"
                )
            except (LocalError, LocalValidationError) as exc:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_ACL_UNVERIFIED", "保护包暂存文件权限无法核验"
                ) from exc
            credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
            _publish_no_replace(
                staged_package.path,
                package_path,
                expected_identity=staging_identity,
            )
            published_package = package_path
            final_identity = staging_identity
            _emit(progress, "publish", "保护包已同卷独占发布")

            # Remove our staging link before work-tree cleanup: after the
            # hardlink the file has two links and cleanup only removes
            # single-link restricted temp files.  The published package stays.
            if _lstat_identity(staged_package.path) != staging_identity:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_PUBLISH_FAILED",
                    "保护包暂存链接发布后身份不一致",
                )
            try:
                os.unlink(backup_fs.extended(staged_package.path))
            except OSError as exc:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_PUBLISH_FAILED",
                    "保护包暂存链接无法清理",
                    details={"error": getattr(exc, "winerror", None) or exc.errno},
                ) from exc
            if os.path.lexists(backup_fs.extended(staged_package.path)):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_PUBLISH_FAILED",
                    "保护包暂存链接仍存在",
                )

            work.cleanup()
            work_closed = True
            if not os.path.lexists(backup_fs.extended(package_path)):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_PUBLISH_FAILED", "发布后的保护包不存在"
                )
            if _lstat_identity(package_path) != final_identity:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_PUBLISH_FAILED", "发布后的保护包身份变化"
                )
            try:
                handle = credentials._open_verified_file(  # noqa: SLF001
                    package_path, owner_sid, "升级前完整保护包"
                )
            except (LocalError, LocalValidationError) as exc:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_ACL_UNVERIFIED", "保护包发布后权限无法核验"
                ) from exc
            credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
            with backup_fs.FileLease(package_path) as lease:
                package_size = lease.size
                package_sha256 = _hash_lease(lease, cancel_event)
            if (
                package_size != staged_package.size
                or package_sha256 != staged_package.sha256
            ):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_VERIFY_FAILED",
                    "发布后的保护包长度或摘要不一致",
                )
            verification = service.verify_protection_package(
                package_path,
                work_root=operation_dir,
                cancel=cancel_event,
                expected_source_revision=source_revision,
                expected_source_bytes=backup_identity[2],
                expected_source_sha256=backup_sha256,
                expected_manifest=staged_package.manifest,
                progress=progress,
            )
            if (
                not verification.verified
                or verification.snapshot_id != staged_package.snapshot_id
                or verification.resource_count != copied_count
                or verification.resource_bytes != copied_bytes
            ):
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_VERIFY_FAILED",
                    "发布后的保护包重读校验不一致",
                )
            _emit(progress, "verify", "发布后的保护包已重新读回校验")

            _check_file_unchanged(
                backup_file,
                owner_sid=owner_sid,
                expected_identity=backup_identity,
                expected_sha256=backup_sha256,
                label="pre-D2 备份",
                cancel=cancel_event,
            )
            manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
            _check_file_unchanged(
                manifest_path,
                owner_sid=owner_sid,
                expected_identity=manifest_identity,
                expected_sha256=manifest_sha256,
                label="pre-D2 备份清单",
                cancel=cancel_event,
            )
            for item in preflight_stats:
                relative = item["path"]
                source = data_root.joinpath(*PurePosixPath(relative).parts)
                try:
                    with backup_fs.FileLease(source) as lease:
                        if _validate_safe_file_lease(
                            lease, owner_sid, "受管资源"
                        ) != expected_identities[relative]:
                            raise UpgradeProtectionError(
                                "UPGRADE_PROTECTION_RESOURCE_DRIFT",
                                "受管资源在保护完成后身份发生变化",
                            )
                except backup_fs.BackupPathError as exc:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_RESOURCE_DRIFT",
                        "受管资源在保护完成后无法核验",
                        details={"path": relative, "reason": exc.code},
                    ) from exc
                if _lstat_identity(source) != expected_identities[relative]:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_RESOURCE_DRIFT",
                        "受管资源路径身份在保护完成后发生变化",
                    )
            if _lstat_identity(package_path) != final_identity:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_VERIFY_FAILED", "最终保护包身份发生变化"
                )
            if cancel_event.is_set():
                raise backup_barrier.SnapshotCancelled("升级前保护已取消")

            resource_manifest_sha256 = hashlib.sha256(
                json.dumps(
                    staged_package.manifest["resources"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            success = True
            return UpgradeProtectionResult(
                operation_id=operation_id,
                operation_dir=operation_dir,
                package_path=package_path,
                operation_relative_path=f"{MIGRATION_BACKUP_DIR}/{operation_id}",
                package_relative_path=(
                    f"{MIGRATION_BACKUP_DIR}/{operation_id}/{PACKAGE_FILENAME}"
                ),
                pre_d2_backup_path=backup_file,
                pre_d2_backup_relative_path=f"{MIGRATION_BACKUP_DIR}/{backup_file.name}",
                pre_d2_manifest_path=manifest_path,
                pre_d2_manifest_relative_path=(
                    f"{MIGRATION_BACKUP_DIR}/{manifest_path.name}"
                ),
                package_bytes=package_size,
                package_sha256=package_sha256,
                snapshot_id=staged_package.snapshot_id,
                source_revision=source_revision,
                target_revision=target_revision,
                source_bytes=backup_identity[2],
                source_sha256=backup_sha256,
                source_schema_sha256=schema_sha256,
                source_digest=source_digest,
                resource_count=copied_count,
                resource_bytes=copied_bytes,
                resource_manifest_sha256=resource_manifest_sha256,
                manifest=staged_package.manifest,
                app_version=app_version_value,
                source_identity=source_identity_value,
                space=space,
            )
        except BaseException as exc:
            if work is not None and not work_closed:
                try:
                    work.detach()
                except Exception as cleanup:  # noqa: BLE001 - preserve primary
                    exc.add_note(f"upgrade protection work detach failed: {cleanup}")
            if published_package is not None and not success:
                quarantined = _quarantine_unverified_package(
                    published_package, final_identity
                )
                if quarantined is not None:
                    exc.add_note(
                        f"unverified protection package quarantined: {quarantined.name}"
                    )
            raise
        finally:
            if work is not None and not work_closed:
                try:
                    work.detach()
                except Exception:  # noqa: BLE001 - cleanup best effort
                    pass
            if op_handle is not None:
                credentials._kernel32.CloseHandle(op_handle)  # noqa: SLF001
            parent_guard.close()
    finally:
        if backup_dir_handle is not None:
            credentials._kernel32.CloseHandle(backup_dir_handle)  # noqa: SLF001
        credentials._kernel32.CloseHandle(data_handle)  # noqa: SLF001


def verify_protection_point(
    package_path: str | Path,
    *,
    work_root: str | Path,
    expected_source_revision: str | None = None,
    expected_source_sha256: str | None = None,
    expected_source_bytes: int | None = None,
    expected_manifest: Mapping[str, Any] | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[[SnapshotProgress], None] | None = None,
) -> ProtectionPackageVerification:
    """Independently validate one plaintext protection package (no install).

    ``work_root`` must be an existing private maintenance directory or a new
    absolute path that the existing PrivateWorkArea may create with the
    current-user+SYSTEM DACL on the same volume.
    """
    package = _absolute(package_path, "保护包")
    root = _absolute(work_root, "验证工作目录")
    _reject_reparse_chain(root.parent)
    cancel_event = cancel if cancel is not None else threading.Event()
    if expected_manifest is not None:
        expected_manifest_value = dict(expected_manifest)
    else:
        expected_manifest_value = None
    service = SnapshotService(
        None,
        app_version="protection-verify",
        source_identity={},
    )
    return service.verify_protection_package(
        package,
        work_root=root,
        cancel=cancel_event,
        expected_source_revision=expected_source_revision,
        expected_source_bytes=expected_source_bytes,
        expected_source_sha256=expected_source_sha256,
        expected_manifest=expected_manifest_value,
        progress=progress,
    )


# ---------------------------------------------------------------------------
# G2-03: persistent operation state and startup/transaction integration
# ---------------------------------------------------------------------------


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _state_integrity(record: dict[str, Any]) -> str:
    copy = dict(record)
    copy.pop("integrity", None)
    return hashlib.sha256(_canonical_bytes(copy)).hexdigest()


def _state_error(message: str) -> LocalDatabaseStateError:
    return LocalDatabaseStateError("LOCAL_UPGRADE_RECOVERY_REQUIRED", message)


def _hex64(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def _int_in_range(value: Any, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _utc_text(value: Any) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _state_identity_ok(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("source_identity type")
    try:
        normal = _normalise_source_identity(value)
    except UpgradeProtectionError as exc:
        raise ValueError("source_identity invalid") from exc
    if normal != value:
        raise ValueError("source_identity non-canonical")
    return normal


def _validate_state_relative(
    value: Any,
    *,
    operation_id: str,
    kind: str,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 500
        or "\x00" in value
        or "\\" in value
        or value.startswith("/")
        or ":" in value
    ):
        raise ValueError(f"{kind} path")
    pure = PurePosixPath(value)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        raise ValueError(f"{kind} path")
    if len(pure.parts) < 2 or pure.parts[0] != MIGRATION_BACKUP_DIR:
        raise ValueError(f"{kind} root")
    if kind == "pre_d2_backup":
        if len(pure.parts) != 2 or _BACKUP_NAME.fullmatch(pure.parts[1]) is None:
            raise ValueError("pre_d2_backup name")
    elif kind == "pre_d2_manifest":
        if (
            len(pure.parts) != 2
            or re.fullmatch(
                r"^pre-D2-\d{8}T\d{6}Z-[0-9a-f]{16}\.manifest\.json$",
                pure.parts[1],
            )
            is None
        ):
            raise ValueError("pre_d2_manifest name")
    elif kind == "protection_package":
        if (
            len(pure.parts) != 3
            or pure.parts[1] != operation_id
            or pure.parts[2] != PACKAGE_FILENAME
        ):
            raise ValueError("protection_package path")
    else:
        raise ValueError("kind")
    return pure.as_posix()


def _validate_state_object(
    data: Any,
    *,
    operation_id: str | None = None,
    expected_sequence: int | None = None,
    previous_integrity: str | None = None,
) -> dict[str, Any]:
    if not isinstance(data, dict) or set(data) != _STATE_FIELDS:
        raise ValueError("state fields")
    if not _int_in_range(data["record_version"], 1, 1):
        raise ValueError("record_version")
    if not isinstance(data["operation_id"], str) or not _OPERATION_ID.fullmatch(data["operation_id"]):
        raise ValueError("operation_id")
    if operation_id is not None and data["operation_id"] != operation_id:
        raise ValueError("operation_id mismatch")
    if not _hex64(data["root_binding"]) or not _hex64(data["group_binding"]):
        raise ValueError("bindings")
    for key in ("source_head", "target_head"):
        value = data[key]
        if not isinstance(value, str) or not 1 <= len(value) <= 128 or "\x00" in value:
            raise ValueError(key)
    app_version = data["app_version"]
    if not isinstance(app_version, str) or not 1 <= len(app_version) <= 128 or "\x00" in app_version:
        raise ValueError("app_version")
    _state_identity_ok(data["source_identity"])
    phase = data["phase"]
    if phase not in _PHASE_SEQUENCE and phase != "aborted":
        raise ValueError("phase")
    sequence = data["sequence"]
    if type(sequence) is not int or sequence < 1:
        raise ValueError("sequence")
    if phase == "aborted":
        if sequence != 2:
            raise ValueError("aborted sequence")
    elif sequence != _PHASE_SEQUENCE[phase]:
        raise ValueError("phase sequence")
    if expected_sequence is not None and sequence != expected_sequence:
        raise ValueError("expected sequence")
    prev = data["previous_integrity"]
    if sequence == 1:
        if prev is not None:
            raise ValueError("previous_integrity first")
    else:
        if not _hex64(prev):
            raise ValueError("previous_integrity")
        if previous_integrity is not None and prev != previous_integrity:
            raise ValueError("previous_integrity chain")
    if not _utc_text(data["utc"]):
        raise ValueError("utc")
    if phase in ("intent", "aborted"):
        for key in (
            "pre_d2_backup",
            "pre_d2_manifest",
            "protection_package",
            "source_schema_sha256",
            "source_digest",
            "resource_manifest_sha256",
            "resource_count",
            "resource_bytes",
            "last_verification",
            "verification_marker_sha256",
        ):
            if data[key] is not None:
                raise ValueError(key)
        if phase == "intent":
            if data["aborted_reason"] is not None:
                raise ValueError("aborted_reason intent")
        else:
            reason = data["aborted_reason"]
            if not isinstance(reason, str) or not 1 <= len(reason) <= 128 or "\x00" in reason:
                raise ValueError("aborted_reason")
    else:
        if data["aborted_reason"] is not None:
            raise ValueError("aborted_reason")
        if phase == "verified":
            if not _hex64(data["verification_marker_sha256"]):
                raise ValueError("verification_marker_sha256")
        elif data["verification_marker_sha256"] is not None:
            raise ValueError("verification_marker_sha256 earlier")
        backup = data["pre_d2_backup"]
        if not isinstance(backup, dict) or set(backup) != {"relative_path", "bytes", "sha256"}:
            raise ValueError("pre_d2_backup")
        backup_rel = _validate_state_relative(
            backup["relative_path"], operation_id=data["operation_id"], kind="pre_d2_backup"
        )
        if not _int_in_range(backup["bytes"], 0, backup_format.MAX_DATABASE_BYTES) or not _hex64(backup["sha256"]):
            raise ValueError("pre_d2_backup values")
        manifest = data["pre_d2_manifest"]
        if not isinstance(manifest, dict) or set(manifest) != {"relative_path", "bytes", "sha256"}:
            raise ValueError("pre_d2_manifest")
        manifest_rel = _validate_state_relative(
            manifest["relative_path"], operation_id=data["operation_id"], kind="pre_d2_manifest"
        )
        expected_manifest = PurePosixPath(backup_rel).with_suffix(".manifest.json").as_posix()
        if manifest_rel != expected_manifest:
            raise ValueError("pre_d2_manifest sibling")
        if not _int_in_range(manifest["bytes"], 0, _PRE_D2_MANIFEST_LIMIT) or not _hex64(manifest["sha256"]):
            raise ValueError("pre_d2_manifest values")
        package = data["protection_package"]
        if not isinstance(package, dict) or set(package) != {"relative_path", "bytes", "sha256", "snapshot_id"}:
            raise ValueError("protection_package")
        _validate_state_relative(
            package["relative_path"], operation_id=data["operation_id"], kind="protection_package"
        )
        if not _int_in_range(package["bytes"], 1, backup_format.MAX_TOTAL_BYTES) or not _hex64(package["sha256"]):
            raise ValueError("protection_package values")
        if not isinstance(package["snapshot_id"], str) or not re.fullmatch(r"^[0-9a-f]{32}$", package["snapshot_id"]):
            raise ValueError("snapshot_id")
        for key in ("source_schema_sha256", "source_digest", "resource_manifest_sha256"):
            if not _hex64(data[key]):
                raise ValueError(key)
        if not _int_in_range(data["resource_count"], 0, backup_format.MAX_MEMBERS):
            raise ValueError("resource_count")
        if not _int_in_range(data["resource_bytes"], 0, backup_format.MAX_EXPANDED_BYTES):
            raise ValueError("resource_bytes")
        verification = data["last_verification"]
        if phase == "committed_pending_verify":
            if verification != {"result": "pending"}:
                raise ValueError("last_verification pending")
        elif phase == "verified":
            expected_keys = {
                "result",
                "checked_at",
                "target_revision",
                "target_database_sha256",
                "source_revision",
                "source_sha256",
                "resource_manifest_sha256",
            }
            if not isinstance(verification, dict) or set(verification) != expected_keys:
                raise ValueError("last_verification verified")
            if (
                verification["result"] != "passed"
                or not _utc_text(verification["checked_at"])
                or verification["target_revision"] != data["target_head"]
                or verification["source_revision"] != data["source_head"]
                or not _hex64(verification["target_database_sha256"])
                or not _hex64(verification["source_sha256"])
                or verification["source_sha256"] != backup["sha256"]
                or verification["resource_manifest_sha256"] != data["resource_manifest_sha256"]
            ):
                raise ValueError("last_verification values")
        elif verification is not None:
            raise ValueError("last_verification earlier")
    integrity = data["integrity"]
    if not _hex64(integrity) or integrity != _state_integrity(data):
        raise ValueError("integrity")
    return dict(data)


def _read_verified_state_bytes(path: Path, owner_sid: str) -> bytes:
    try:
        handle = credentials._open_verified_file(  # noqa: SLF001
            path, owner_sid, "升级保护状态文件"
        )
    except (LocalError, LocalValidationError) as exc:
        raise _state_error("升级保护状态文件权限无法核验；已暂停写入和自动备份") from exc
    credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
    try:
        with backup_fs.FileLease(path) as lease:
            if lease.size > _STATE_FILE_LIMIT:
                raise _state_error("升级保护状态文件过大；已暂停写入和自动备份")
            chunks = []
            remaining = lease.size
            while remaining:
                chunk = lease.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise _state_error("升级保护状态文件读取提前结束；已暂停写入和自动备份")
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)
    except backup_fs.BackupPathError as exc:
        raise _state_error("升级保护状态文件无法读取；已暂停写入和自动备份") from exc


def _parse_state_bytes(raw: bytes, *, operation_id: str | None) -> dict[str, Any]:
    try:
        data = backup_validate.parse_manifest_json(raw)
        return _validate_state_object(data, operation_id=operation_id)
    except (ValueError, backup_validate.BackupValidationError) as exc:
        raise _state_error("升级保护状态文件损毁或字段不合法；已暂停写入和自动备份") from exc


def _load_state_chain(
    operation_dir: Path, *, owner_sid: str, allow_empty: bool = False
) -> tuple[dict[str, Any], ...]:
    operation_id = operation_dir.name
    if (
        not operation_dir.is_dir()
        or credentials._is_reparse_point(operation_dir)  # noqa: SLF001
    ):
        raise _state_error("升级保护操作目录不合法；已暂停写入和自动备份")
    try:
        handle = credentials._open_managed_dir(  # noqa: SLF001
            operation_dir, owner_sid
        )
    except (LocalError, LocalValidationError) as exc:
        raise _state_error("升级保护操作目录权限无法核验；已暂停写入和自动备份") from exc
    credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
    files: list[tuple[int, str, Path]] = []
    try:
        names = sorted(os.listdir(backup_fs.extended(operation_dir)))
    except OSError as exc:
        raise _state_error("升级保护操作目录无法读取；已暂停写入和自动备份") from exc
    for name in names:
        if not name.startswith("state-"):
            continue
        match = _STATE_FILE_RE.fullmatch(name)
        if match is None:
            raise _state_error("升级保护状态文件名不合法；已暂停写入和自动备份")
        path = operation_dir / name
        if not path.is_file() or credentials._is_reparse_point(path):  # noqa: SLF001
            raise _state_error("升级保护状态文件不是普通文件；已暂停写入和自动备份")
        files.append((int(match.group(1)), match.group(2), path))
    if not files:
        if allow_empty:
            return ()
        raise _state_error("孤立的新式升级保护目录缺少状态记录；已暂停写入和自动备份")
    files.sort(key=lambda item: item[0])
    if [item[0] for item in files] != list(range(1, len(files) + 1)):
        raise _state_error("升级保护状态序次不连续；已暂停写入和自动备份")
    chain: list[dict[str, Any]] = []
    for index, (seq, phase_in_name, path) in enumerate(files, start=1):
        raw = _read_verified_state_bytes(path, owner_sid)
        try:
            parsed = backup_validate.parse_manifest_json(raw)
            previous_integrity = chain[-1]["integrity"] if chain else None
            record = _validate_state_object(
                parsed,
                operation_id=operation_id,
                expected_sequence=seq,
                previous_integrity=previous_integrity,
            )
        except (ValueError, backup_validate.BackupValidationError) as exc:
            raise _state_error("升级保护状态文件损毁或字段不合法；已暂停写入和自动备份") from exc
        if record["phase"] != phase_in_name:
            raise _state_error("升级保护状态文件名与阶段不一致；已暂停写入和自动备份")
        if chain:
            previous = chain[-1]
            if record["phase"] not in _TRANSITIONS[previous["phase"]]:
                raise _state_error("升级保护阶段转移不合法；已暂停写入和自动备份")
            immutable = _CORE_IMMUTABLE_STATE_FIELDS
            if previous["phase"] != "intent":
                immutable = _IMMUTABLE_STATE_FIELDS
            for field in immutable:
                if record[field] != previous[field]:
                    raise _state_error("升级保护状态不可变字段发生变化；已暂停写入和自动备份")
        chain.append(record)
        if record["phase"] == "verified":
            _verify_verified_marker(operation_dir, record, owner_sid)
    return tuple(chain)


def _create_restricted_file(path: Path, owner_sid: str) -> int:
    if os.path.lexists(backup_fs.extended(path)):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_STATE_FAILED", "状态临时文件已存在"
        )
    sa = credentials._make_security_attributes(owner_sid)  # noqa: SLF001
    handle = credentials.INVALID_HANDLE_VALUE
    try:
        handle = credentials._kernel32.CreateFileW(  # noqa: SLF001
            backup_fs.extended(path),
            credentials.GENERIC_WRITE,
            0,
            ctypes.byref(sa),
            credentials.CREATE_NEW,
            credentials.FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle == credentials.INVALID_HANDLE_VALUE:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "无法创建受限状态文件"
            )
        try:
            return msvcrt.open_osfhandle(
                int(handle), os.O_WRONLY | getattr(os, "O_BINARY", 0)
            )
        except OSError as exc:
            credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "无法接管受限状态文件句柄"
            ) from exc
    finally:
        credentials._free_sa(sa)  # noqa: SLF001


def _write_marker_file(operation_dir: Path, data: bytes, owner_sid: str) -> None:
    final = operation_dir / "verification.marker"
    temp = operation_dir / f".verification-{secrets.token_hex(8)}.tmp"
    fd = -1
    try:
        fd = _create_restricted_file(temp, owner_sid)
        with os.fdopen(fd, "wb") as out:
            fd = -1
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if _read_verified_state_bytes(temp, owner_sid) != data:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "完成标记临时文件读回不一致"
            )
        try:
            os.replace(backup_fs.extended(temp), backup_fs.extended(final))
        except OSError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "完成标记无法原子更新"
            ) from exc
        if _read_verified_state_bytes(final, owner_sid) != data:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "完成标记发布后读回不一致"
            )
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if os.path.lexists(backup_fs.extended(temp)):
            try:
                os.unlink(backup_fs.extended(temp))
            except OSError:
                pass


def _verify_verified_marker(
    operation_dir: Path, state: dict[str, Any], owner_sid: str
) -> None:
    path = operation_dir / "verification.marker"
    if not os.path.isfile(backup_fs.extended(path)):
        raise _state_error("完成状态缺少验证标记；拒绝伪造 verified")
    raw = _read_verified_state_bytes(path, owner_sid)
    if hashlib.sha256(raw).hexdigest() != state["verification_marker_sha256"]:
        raise _state_error("完成状态验证标记摘要不符；拒绝伪造 verified")
    try:
        marker = backup_validate.parse_manifest_json(raw)
    except backup_validate.BackupValidationError as exc:
        raise _state_error("完成状态验证标记损毁；拒绝伪造 verified") from exc
    expected_keys = {
        "kind",
        "operation_id",
        "root_binding",
        "group_binding",
        "source_head",
        "target_head",
        "source_digest",
        "resource_manifest_sha256",
        "package_sha256",
        "source_sha256",
        "target_database_sha256",
        "checked_at",
        "nonce",
    }
    if not isinstance(marker, dict) or set(marker) != expected_keys or marker.get("kind") != "upg-verified-v1":
        raise _state_error("完成状态验证标记字段不合法；拒绝伪造 verified")
    verification = state.get("last_verification") or {}
    if (
        marker["operation_id"] != state["operation_id"]
        or marker["root_binding"] != state["root_binding"]
        or marker["group_binding"] != state["group_binding"]
        or marker["source_head"] != state["source_head"]
        or marker["target_head"] != state["target_head"]
        or marker["source_digest"] != state["source_digest"]
        or marker["resource_manifest_sha256"] != state["resource_manifest_sha256"]
        or marker["package_sha256"] != state["protection_package"]["sha256"]
        or marker["source_sha256"] != state["pre_d2_backup"]["sha256"]
        or marker["target_database_sha256"] != verification.get("target_database_sha256")
        or marker["checked_at"] != verification.get("checked_at")
        or not isinstance(marker["nonce"], str)
        or re.fullmatch(r"^[0-9a-f]{32}$", marker["nonce"]) is None
    ):
        raise _state_error("完成状态验证标记与记录不一致；拒绝伪造 verified")


def _write_state_record(
    operation_dir: Path,
    record: dict[str, Any],
    *,
    owner_sid: str,
) -> Path:
    sequence = int(record["sequence"])
    phase = str(record["phase"])
    final = operation_dir / f"state-{sequence:04d}-{phase}.json"
    if os.path.lexists(backup_fs.extended(final)):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_STATE_FAILED", "状态目标文件已存在，拒绝覆盖"
        )
    data = _canonical_bytes(record) + b"\n"
    temp = operation_dir / (
        f".state-{sequence:04d}-{phase}-{secrets.token_hex(8)}.tmp"
    )
    fd = -1
    try:
        fd = _create_restricted_file(temp, owner_sid)
        with os.fdopen(fd, "wb") as out:
            fd = -1
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if _read_verified_state_bytes(temp, owner_sid) != data:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "状态临时文件读回不一致"
            )
        try:
            os.link(backup_fs.extended(temp), backup_fs.extended(final))
        except FileExistsError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "状态目标已存在，拒绝覆盖"
            ) from exc
        except OSError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "状态文件无法原子发布"
            ) from exc
        try:
            os.unlink(backup_fs.extended(temp))
        except OSError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "状态临时文件无法清理"
            ) from exc
        if _read_verified_state_bytes(final, owner_sid) != data:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_STATE_FAILED", "状态文件发布后读回不一致"
            )
        _load_state_chain(operation_dir, owner_sid=owner_sid)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if os.path.lexists(backup_fs.extended(temp)):
            try:
                os.unlink(backup_fs.extended(temp))
            except OSError:
                pass
        raise
    return final


def _initial_intent_record(operation: UpgradeOperation, *, previous_integrity=None) -> dict[str, Any]:
    record = {
        "record_version": _STATE_VERSION,
        "operation_id": operation.operation_id,
        "root_binding": operation.root_binding,
        "group_binding": operation.group_binding,
        "source_head": operation.source_revision,
        "target_head": operation.target_revision,
        "app_version": operation.app_version,
        "source_identity": dict(operation.source_identity),
        "phase": "intent",
        "sequence": 1,
        "previous_integrity": None,
        "utc": _utc_iso(),
        "pre_d2_backup": None,
        "pre_d2_manifest": None,
        "protection_package": None,
        "source_schema_sha256": None,
        "source_digest": None,
        "resource_manifest_sha256": None,
        "resource_count": None,
        "resource_bytes": None,
        "last_verification": None,
        "aborted_reason": None,
        "verification_marker_sha256": None,
    }
    record["integrity"] = _state_integrity(record)
    _validate_state_object(record, operation_id=operation.operation_id)
    return record


def _append_state(
    operation_dir: Path,
    updated_immutable: dict[str, Any],
    phase: str,
    *,
    last_verification: dict[str, Any] | None = None,
    aborted_reason: str | None = None,
    verification_marker_sha256: str | None = None,
    owner_sid: str,
) -> dict[str, Any]:
    chain = _load_state_chain(operation_dir, owner_sid=owner_sid)
    previous = chain[-1]
    if phase not in _TRANSITIONS[previous["phase"]]:
        raise _state_error("升级保护阶段转移不合法；已停止且不覆盖原状态")
    record = {
        key: previous[key] for key in _IMMUTABLE_STATE_FIELDS
    }
    record.update(updated_immutable)
    record.update(
        {
            "phase": phase,
            "sequence": int(previous["sequence"]) + 1,
            "previous_integrity": previous["integrity"],
            "utc": _utc_iso(),
            "last_verification": last_verification,
            "aborted_reason": aborted_reason,
            "verification_marker_sha256": verification_marker_sha256,
        }
    )
    record["integrity"] = _state_integrity(record)
    try:
        _validate_state_object(
            record,
            operation_id=operation_dir.name,
            expected_sequence=previous["sequence"] + 1,
            previous_integrity=previous["integrity"],
        )
    except ValueError as exc:
        raise _state_error("升级保护新状态字段不合法；已停止且不覆盖原状态") from exc
    _write_state_record(operation_dir, record, owner_sid=owner_sid)
    return record


def _root_binding(data_root: Path) -> str:
    info = os.stat(backup_fs.extended(data_root))
    return hashlib.sha256(
        _canonical_bytes(
            {
                "kind": "upg-root-v1",
                "path": os.path.normcase(str(data_root)),
                "volume": int(info.st_dev),
                "dir_id": int(info.st_ino),
            }
        )
    ).hexdigest()


def _group_binding(data_root: Path, db_path: Path, root_binding: str) -> str:
    assets = data_root / "observations" / "assets"
    assets_identity = None
    if os.path.isdir(backup_fs.extended(assets)):
        info = os.stat(backup_fs.extended(assets))
        assets_identity = [int(info.st_dev), int(info.st_ino)]
    db_identity = None
    if os.path.isfile(backup_fs.extended(db_path)):
        info = os.stat(backup_fs.extended(db_path))
        db_identity = [int(info.st_dev), int(info.st_ino)]
    return hashlib.sha256(
        _canonical_bytes(
            {
                "kind": "upg-group-v2",
                "root": root_binding,
                "db_name": db_path.name,
                "db_identity": db_identity,
                "assets": assets_identity,
            }
        )
    ).hexdigest()


def _resolve_state_path(data_root: Path, relative_path: str, kind: str, operation_id: str) -> Path:
    validated = _validate_state_relative(
        relative_path, operation_id=operation_id, kind=kind
    )
    path = data_root.joinpath(*PurePosixPath(validated).parts)
    _reject_reparse_chain(path.parent)
    return path


def _list_operation_dirs(
    data_root: Path, *, root_binding: str, group_binding: str, owner_sid: str
) -> list[tuple[Path, tuple[dict[str, Any], ...], dict[str, Any]]]:
    backup_dir = data_root / MIGRATION_BACKUP_DIR
    if not backup_dir.exists():
        return []
    if not backup_dir.is_dir() or credentials._is_reparse_point(backup_dir):  # noqa: SLF001
        raise _state_error("升级保护目录不合法；已暂停写入和自动备份")
    try:
        names = sorted(os.listdir(backup_fs.extended(backup_dir)))
    except OSError as exc:
        raise _state_error("升级保护目录无法读取；已暂停写入和自动备份") from exc
    op_names: list[str] = []
    for name in names:
        if _OPERATION_ID.fullmatch(name):
            op_names.append(name)
        elif _BACKUP_NAME.fullmatch(name) or _BACKUP_MANIFEST_NAME.fullmatch(name):
            continue
        else:
            raise _state_error("迁移备份目录含未知或异常条目；已暂停写入和自动备份")
    if not op_names:
        return []
    try:
        handle = backup_fs._open_directory(backup_dir)  # noqa: SLF001
    except backup_fs.BackupPathError as exc:
        raise _state_error("升级保护目录无法核验；已暂停写入和自动备份") from exc
    try:
        _validate_safe_handle_dacl(handle, owner_sid, "迁移备份目录")
    except UpgradeProtectionError as exc:
        credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
        raise _state_error("升级保护目录权限不可证；已暂停写入和自动备份") from exc
    credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
    operations: list[tuple[Path, tuple[dict[str, Any], ...], dict[str, Any]]] = []
    for name in op_names:
        op_dir = backup_dir / name
        if not op_dir.is_dir() or credentials._is_reparse_point(op_dir):  # noqa: SLF001
            raise _state_error("孤立或异常的新式升级保护目录；已暂停写入和自动备份")
        chain = _load_state_chain(op_dir, owner_sid=owner_sid)
        latest = chain[-1]
        if latest["phase"] not in _TERMINAL_PHASES:
            for record in chain:
                if (
                    record["root_binding"] != root_binding
                    or record["group_binding"] != group_binding
                ):
                    raise _state_error(
                        "升级保护记录根或活动组绑定不符；已暂停写入和自动备份"
                    )
        operations.append((op_dir, chain, latest))
    return operations


def _scan_asset_upper(data_root: Path) -> tuple[int, int]:
    root = data_root / "observations" / "assets"
    if not root.exists():
        return 0, 0
    if credentials._is_reparse_point(root):  # noqa: SLF001
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "受管资源目录包含重解析点或链接"
        )
    total = 0
    count = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(backup_fs.extended(current)) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    if getattr(info, "st_file_attributes", 0) & _REPARSE:
                        raise UpgradeProtectionError(
                            "UPGRADE_PROTECTION_PATH_UNSAFE",
                            "受管资源目录包含重解析点或链接",
                        )
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        total += int(info.st_size)
                        count += 1
                        if total > backup_format.MAX_EXPANDED_BYTES or count > backup_format.MAX_MEMBERS:
                            raise backup_format.BackupFormatError(
                                "BACKUP_SIZE_INVALID", "备份资源数量或展开体积超过上限"
                            )
        except OSError as exc:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_RESOURCE_INVALID", "受管资源目录无法扫描"
            ) from exc
    return count, total


def _resolve_metadata(
    runtime: Any,
    app_version: str | None,
    source_identity: Mapping[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    metadata = None
    provider = getattr(runtime, "upgrade_protection_metadata", None)
    if callable(provider):
        metadata = provider()
    elif isinstance(provider, Mapping):
        metadata = provider
    if metadata is not None:
        if not isinstance(metadata, Mapping):
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_MANIFEST_INVALID", "保护元数据必须为对象"
            )
        if app_version is None:
            app_version = metadata.get("app_version")
        if source_identity is None:
            source_identity = metadata.get("source_identity")
    if app_version is None:
        app_version = getattr(runtime, "app_version", None)
    if source_identity is None:
        source_identity = getattr(runtime, "source_identity", None)
    version = _normalise_app_version(runtime, app_version)
    identity = _normalise_source_identity(source_identity)
    return version, identity


def _create_operation_dir(operation_dir: Path, owner_sid: str) -> Any:
    if os.path.lexists(backup_fs.extended(operation_dir)):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_TARGET_EXISTS", "操作目录已存在，拒绝复用"
        )
    sa = credentials._make_security_attributes(owner_sid)  # noqa: SLF001
    try:
        created = credentials._kernel32.CreateDirectoryW(  # noqa: SLF001
            backup_fs.extended(operation_dir), ctypes.byref(sa)
        )
        create_error = ctypes.get_last_error()
    finally:
        credentials._free_sa(sa)  # noqa: SLF001
    if not created:
        if create_error == 183:
            raise UpgradeProtectionError(
                "UPGRADE_PROTECTION_TARGET_EXISTS", "操作目录已存在，拒绝复用"
            )
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE",
            "无法创建受限升级保护操作目录",
            details={"error": int(create_error)},
        )
    try:
        return credentials._open_managed_dir(operation_dir, owner_sid)  # noqa: SLF001
    except (LocalError, LocalValidationError) as exc:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_ACL_UNVERIFIED", "新操作目录权限无法核验"
        ) from exc


def begin_upgrade_operation(
    runtime: Any,
    source_revision: str,
    target_revision: str | None = None,
    *,
    operation_id: str | None = None,
    app_version: str | None = None,
    source_identity: Mapping[str, Any] | None = None,
    notice_callback: Callable[[dict[str, Any]], Any] | None = None,
) -> UpgradeOperation:
    """Preflight old-head paths/space, create restricted op dir and write intent.

    No backup, package or active-DB write occurs here. The caller must hold the
    runtime root lock and call ``complete_upgrade_protection`` after creating
    the pre-D2 SQLite backup through the existing runtime method.
    """
    actual_target = _check_known_old_head(source_revision)
    if target_revision is not None and target_revision != actual_target:
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_TARGET_HEAD_INVALID", "升级目标头与当前迁移头不一致"
        )
    version, identity = _resolve_metadata(runtime, app_version, source_identity)
    if operation_id is None:
        operation_id = secrets.token_hex(16)
    if not isinstance(operation_id, str) or not _OPERATION_ID.fullmatch(operation_id):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_OPERATION_INVALID", "升级保护操作标识不合法"
        )
    data_root = _absolute(runtime.data_dir, "数据根")
    if not data_root.is_dir():
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "数据根不存在或不是目录"
        )
    _reject_reparse_chain(data_root)
    backup_dir = data_root / MIGRATION_BACKUP_DIR
    backup_exists = backup_dir.exists()
    if backup_exists and (
        not backup_dir.is_dir() or credentials._is_reparse_point(backup_dir)  # noqa: SLF001
    ):
        raise UpgradeProtectionError(
            "UPGRADE_PROTECTION_PATH_UNSAFE", "迁移备份目录不合法"
        )
    if backup_exists:
        _reject_reparse_chain(backup_dir)
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    data_handle = _open_safe_existing_dir(data_root, owner_sid, "数据根")
    backup_handle = None
    try:
        if backup_exists:
            backup_handle = _open_safe_existing_dir(
                backup_dir, owner_sid, "迁移备份目录"
            )
        try:
            data_stat = os.stat(backup_fs.extended(data_root))
            db_path = _absolute(runtime.db_path, "活动数据库")
            if not db_path.is_file():
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_MISSING", "活动数据库文件不存在"
                )
            db_stat = os.stat(backup_fs.extended(db_path))
            volume = int(data_stat.st_dev)
            if int(db_stat.st_dev) != volume:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_NOT_SAME_VOLUME",
                    "保护目录、备份与活动数据库必须位于同一卷",
                )
            if backup_handle is not None:
                if os.stat(backup_fs.extended(backup_dir)).st_dev != volume:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_NOT_SAME_VOLUME",
                        "保护目录、备份与活动数据库必须位于同一卷",
                    )
            wal_path = db_path.with_name(db_path.name + "-wal")
            wal_size = (
                wal_path.stat().st_size
                if wal_path.is_file() and not credentials._is_reparse_point(wal_path)  # noqa: SLF001
                else 0
            )
            try:
                with open(backup_fs.extended(db_path), "rb") as handle:
                    header = handle.read(100)
            except OSError as exc:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SOURCE_UNREADABLE", "活动数据库头部无法读取"
                ) from exc
            page_size = 4096
            if len(header) >= 18:
                raw_page = int.from_bytes(header[16:18], "big")
                if raw_page == 1:
                    raw_page = 65536
                if raw_page in (512, 1024, 2048, 4096, 8192, 16384, 32768, 65536):
                    page_size = raw_page
            source_bytes_upper = int(db_stat.st_size) + int(wal_size) + page_size + 4096
            if source_bytes_upper > backup_format.MAX_DATABASE_BYTES:
                raise backup_format.BackupFormatError(
                    "BACKUP_DB_TOO_LARGE", "备份数据库超过大小上限"
                )
            resource_count_upper, resource_bytes_upper = _scan_asset_upper(data_root)
            base_space = _estimate_space(
                source_bytes_upper,
                resource_count_upper,
                resource_bytes_upper,
                10**18,
            )
            estimated_peak = (
                source_bytes_upper
                + _PRE_D2_MANIFEST_RESERVE_BYTES
                + base_space.estimated_peak_bytes
                + _MIGRATION_GROWTH_RESERVE_BYTES
            )
            required_free = (
                source_bytes_upper
                + _PRE_D2_MANIFEST_RESERVE_BYTES
                + base_space.required_free_bytes
                + _MIGRATION_GROWTH_RESERVE_BYTES
            )
            try:
                available_free = int(shutil.disk_usage(data_root).free)
            except OSError as exc:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SPACE_UNVERIFIED", "无法测量同卷可用空间"
                ) from exc
            if available_free < required_free:
                raise UpgradeProtectionError(
                    "UPGRADE_PROTECTION_SPACE_INSUFFICIENT",
                    "本机保护所需空间不足，已停止升级前迁移",
                    details={
                        "required_free_bytes": required_free,
                        "available_free_bytes": available_free,
                        "estimated_peak_bytes": estimated_peak,
                    },
                )
            root_binding = _root_binding(data_root)
            group_binding = _group_binding(data_root, db_path, root_binding)
            operation_dir = backup_dir / operation_id
            preflight = UpgradeProtectionPreflight(
                operation_id=operation_id,
                operation_relative_path=f"{MIGRATION_BACKUP_DIR}/{operation_id}",
                package_relative_path=(
                    f"{MIGRATION_BACKUP_DIR}/{operation_id}/{PACKAGE_FILENAME}"
                ),
                source_revision=source_revision,
                target_revision=actual_target,
                app_version=version,
                source_identity=identity,
                notice=PROTECTION_NOTICE,
                source_backup_bytes_upper=source_bytes_upper,
                resource_count_upper=resource_count_upper,
                resource_bytes_upper=resource_bytes_upper,
                estimated_peak_bytes=estimated_peak,
                migration_growth_reserve_bytes=_MIGRATION_GROWTH_RESERVE_BYTES,
                required_free_bytes=required_free,
                available_free_bytes=available_free,
                same_volume=True,
                root_binding=root_binding,
                group_binding=group_binding,
            )
            callback = notice_callback
            if callback is None:
                callback = getattr(runtime, "upgrade_protection_notice_callback", None)
            if callback is not None:
                if not callable(callback):
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_CALLBACK_INVALID", "升级前提示回调不可调用"
                    )
                result = callback(preflight.notice_payload())
                if result is False:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_DECLINED",
                        "升级前保护已取消，未执行迁移",
                    )
            if backup_handle is None:
                try:
                    backup_dir.mkdir()
                except OSError as exc:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_PATH_UNSAFE", "无法创建同卷备份目录"
                    ) from exc
                if (
                    not backup_dir.is_dir()
                    or credentials._is_reparse_point(backup_dir)  # noqa: SLF001
                ):
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_PATH_UNSAFE", "迁移备份目录不合法"
                    )
                backup_handle = _open_safe_existing_dir(
                    backup_dir, owner_sid, "迁移备份目录"
                )
                if os.stat(backup_fs.extended(backup_dir)).st_dev != volume:
                    raise UpgradeProtectionError(
                        "UPGRADE_PROTECTION_NOT_SAME_VOLUME",
                        "保护目录、备份与活动数据库必须位于同一卷",
                    )
            parent_guard = backup_fs.DirectoryGuard(backup_dir)
            parent_guard.__enter__()
            op_handle = None
            try:
                op_handle = _create_operation_dir(operation_dir, owner_sid)
                operation = UpgradeOperation(
                    operation_id=operation_id,
                    operation_dir=operation_dir,
                    source_revision=source_revision,
                    target_revision=actual_target,
                    app_version=version,
                    source_identity=identity,
                    root_binding=root_binding,
                    group_binding=group_binding,
                    preflight=preflight,
                    intent_state={},
                )
                intent = _initial_intent_record(operation)
                _write_state_record(operation_dir, intent, owner_sid=owner_sid)
                object.__setattr__(operation, "intent_state", intent)
                runtime.upgrade_protection_notice = preflight.notice_payload()
                runtime.upgrade_protection_state = intent
                return operation
            finally:
                if op_handle is not None:
                    credentials._kernel32.CloseHandle(op_handle)  # noqa: SLF001
                parent_guard.close()
        finally:
            if backup_handle is not None:
                credentials._kernel32.CloseHandle(backup_handle)  # noqa: SLF001
    finally:
        credentials._kernel32.CloseHandle(data_handle)  # noqa: SLF001


def _pre_d2_manifest_fact(
    data_root: Path,
    backup_rel: str,
    manifest_rel: str,
    *,
    backup_bytes: int,
    backup_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest_path = data_root.joinpath(*PurePosixPath(manifest_rel).parts)
    return (
        {
            "relative_path": backup_rel,
            "bytes": int(backup_bytes),
            "sha256": backup_sha256,
        },
        {
            "relative_path": manifest_rel,
            "bytes": manifest_path.stat().st_size,
            "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        },
    )


def complete_upgrade_protection(
    operation: UpgradeOperation,
    runtime: Any,
    backup_path: str | Path,
    *,
    guard: Any | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[[SnapshotProgress], None] | None = None,
) -> UpgradeProtectionResult:
    """Finish protection for an existing intent operation and persist protected."""
    backup_file = _absolute(backup_path, "pre-D2 备份")
    data_root = _absolute(runtime.data_dir, "数据根")
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    chain = _load_state_chain(operation.operation_dir, owner_sid=owner_sid)
    if len(chain) != 1 or chain[0]["phase"] != "intent":
        raise _state_error("升级保护操作不是 intent 状态，无法继续写入保护点")
    result = prepare_upgrade_protection(
        runtime,
        backup_file,
        source_revision=operation.source_revision,
        operation_id=operation.operation_id,
        app_version=operation.app_version,
        source_identity=operation.source_identity,
        guard=guard,
        cancel=cancel,
        progress=progress,
        _existing_operation_dir=operation.operation_dir,
    )
    backup_rel = result.pre_d2_backup_relative_path
    manifest_rel = result.pre_d2_manifest_relative_path
    backup_fact, manifest_fact = _pre_d2_manifest_fact(
        data_root,
        backup_rel,
        manifest_rel,
        backup_bytes=result.source_bytes,
        backup_sha256=result.source_sha256,
    )
    package_rel = result.package_relative_path
    package_fact = {
        "relative_path": package_rel,
        "bytes": result.package_bytes,
        "sha256": result.package_sha256,
        "snapshot_id": result.snapshot_id,
    }
    protected = _append_state(
        operation.operation_dir,
        {
            "pre_d2_backup": backup_fact,
            "pre_d2_manifest": manifest_fact,
            "protection_package": package_fact,
            "source_schema_sha256": result.source_schema_sha256,
            "source_digest": result.source_digest,
            "resource_manifest_sha256": result.resource_manifest_sha256,
            "resource_count": result.resource_count,
            "resource_bytes": result.resource_bytes,
        },
        "protected",
        last_verification=None,
        aborted_reason=None,
        owner_sid=owner_sid,
    )
    runtime.upgrade_protection_state = protected
    return result


def _active_db_readonly(db_path: Path) -> sqlite3.Connection:
    uri = "file:" + quote(str(backup_fs.extended(db_path)), safe="") + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("PRAGMA query_only=ON")
        return conn
    except sqlite3.Error as exc:
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_RECOVERY_REQUIRED", "无法只读核验活动数据库；已暂停写入和自动备份"
        ) from exc


def _active_old_db_matches_state(
    db_path: Path, state: dict[str, Any], guard: Any
) -> None:
    wal = db_path.with_name(db_path.name + "-wal")
    shm = db_path.with_name(db_path.name + "-shm")
    wal_existed = wal.exists()
    shm_existed = shm.exists()
    try:
        connection = _active_db_readonly(db_path)
        try:
            revision = d1_digest.single_revision(connection)
            schema = d1_digest.capture_schema(connection)
            digest = d1_digest.digest(connection, schema)
        finally:
            connection.close()
    except d1_digest.DigestSchemaError as exc:
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_SOURCE_DRIFT",
            "升级前旧数据摘要无法核对；已暂停写入和自动备份",
        ) from exc
    finally:
        if not wal_existed and wal.exists() and wal.stat().st_size == 0:
            try:
                wal.unlink()
                if not shm_existed and shm.exists() and shm.stat().st_size == 0:
                    shm.unlink()
            except OSError:
                pass
    schema_sha = hashlib.sha256(
        json.dumps(
            {key: list(value) for key, value in sorted(schema.items())},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    guard_schema = {key: tuple(value) for key, value in dict(getattr(guard, "schema", {})).items()}
    if (
        revision != state["source_head"]
        or schema != guard_schema
        or schema_sha != state["source_schema_sha256"]
        or digest != state["source_digest"]
        or digest != getattr(guard, "expected_digest", None)
        or getattr(guard, "source_revision", None) != state["source_head"]
    ):
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_SOURCE_DRIFT",
            "升级前源数据库已变化，已暂停写入和自动备份",
        )


def _guard_matches_state(guard: Any, state: dict[str, Any]) -> bool:
    if guard is None:
        return False
    schema = {key: tuple(value) for key, value in dict(getattr(guard, "schema", {})).items()}
    schema_sha = hashlib.sha256(
        json.dumps(
            {key: list(value) for key, value in sorted(schema.items())},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return (
        getattr(guard, "source_revision", None) == state["source_head"]
        and getattr(guard, "expected_digest", None) == state["source_digest"]
        and schema_sha == state["source_schema_sha256"]
    )


def _guard_for_state(runtime: Any, backup_path: Path, state: dict[str, Any], guard: Any | None) -> Any:
    if guard is None:
        try:
            guard = runtime._build_upgrade_guard(  # noqa: SLF001
                backup_path, state["source_head"]
            )
        except Exception as exc:  # noqa: BLE001 - refusal preserves both sides
            raise LocalDatabaseStateError(
                "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                "无法从旧保护副本重建升级守卫；已暂停写入和自动备份",
            ) from exc
    if not _guard_matches_state(guard, state):
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_RECOVERY_REQUIRED",
            "升级守卫与原保护记录不一致；已暂停写入和自动备份",
        )
    return guard


def _verify_backup_and_manifest_files(
    data_root: Path, state: dict[str, Any], owner_sid: str
) -> tuple[Path, Path]:
    backup = state["pre_d2_backup"]
    manifest = state["pre_d2_manifest"]
    backup_path = _resolve_state_path(
        data_root, backup["relative_path"], "pre_d2_backup", state["operation_id"]
    )
    manifest_path = _resolve_state_path(
        data_root, manifest["relative_path"], "pre_d2_manifest", state["operation_id"]
    )
    try:
        with backup_fs.FileLease(backup_path) as lease:
            _validate_safe_file_lease(lease, owner_sid, "pre-D2 备份")
            digest = _hash_lease(lease, threading.Event())
            if lease.size != backup["bytes"] or digest != backup["sha256"]:
                raise _state_error("pre-D2 备份原件与保护记录不一致；已暂停写入和自动备份")
        with backup_fs.FileLease(manifest_path) as lease:
            _validate_safe_file_lease(lease, owner_sid, "pre-D2 备份清单")
            if lease.size != manifest["bytes"]:
                raise _state_error("pre-D2 备份清单与保护记录不一致；已暂停写入和自动备份")
            chunks = []
            remaining = lease.size
            while remaining:
                chunk = lease.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise _state_error("pre-D2 备份清单读取提前结束；已暂停写入和自动备份")
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            digest = hashlib.sha256(raw).hexdigest()
            if digest != manifest["sha256"]:
                raise _state_error("pre-D2 备份清单摘要与保护记录不一致；已暂停写入和自动备份")
    except backup_fs.BackupPathError as exc:
        raise _state_error("旧保护原件或清单无法读取；已暂停写入和自动备份") from exc
    match = _BACKUP_NAME.fullmatch(backup_path.name)
    if match is None:
        raise _state_error("旧保护备份命名不合法；已暂停写入和自动备份")
    _validate_pre_d2_manifest(
        raw,
        source_revision=state["source_head"],
        stamp=match.group(1),
        digest=backup["sha256"],
    )
    return backup_path, manifest_path


def _verify_package_against_state(
    data_root: Path,
    operation_dir: Path,
    state: dict[str, Any],
    owner_sid: str,
) -> ProtectionPackageVerification:
    package = state["protection_package"]
    package_path = _resolve_state_path(
        data_root,
        package["relative_path"],
        "protection_package",
        state["operation_id"],
    )
    try:
        handle = credentials._open_verified_file(  # noqa: SLF001
            package_path, owner_sid, "升级前完整保护包"
        )
    except (LocalError, LocalValidationError) as exc:
        raise _state_error("升级保护包权限或身份无法核验；已暂停写入和自动备份") from exc
    credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
    try:
        with backup_fs.FileLease(package_path) as lease:
            digest = _hash_lease(lease, threading.Event())
            if lease.size != package["bytes"] or digest != package["sha256"]:
                raise _state_error("升级保护包与保护记录不一致；已暂停写入和自动备份")
    except backup_fs.BackupPathError as exc:
        raise _state_error("升级保护包无法读取；已暂停写入和自动备份") from exc
    try:
        verification = verify_protection_point(
            package_path,
            work_root=operation_dir,
            expected_source_revision=state["source_head"],
            expected_source_sha256=state["pre_d2_backup"]["sha256"],
            expected_source_bytes=state["pre_d2_backup"]["bytes"],
        )
    except Exception as exc:  # noqa: BLE001 - source verification refusal
        raise _state_error("升级保护包源验证失败；已暂停写入和自动备份") from exc
    manifest = verification.manifest
    resource_digest = hashlib.sha256(
        json.dumps(
            manifest["resources"],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    if (
        verification.source_revision != state["source_head"]
        or verification.source_sha256 != state["pre_d2_backup"]["sha256"]
        or verification.source_bytes != state["pre_d2_backup"]["bytes"]
        or verification.snapshot_id != package["snapshot_id"]
        or verification.resource_count != state["resource_count"]
        or verification.resource_bytes != state["resource_bytes"]
        or resource_digest != state["resource_manifest_sha256"]
        or manifest.get("app_version") != state["app_version"]
        or manifest.get("source_identity") != state["source_identity"]
    ):
        raise _state_error("升级保护包清单与保护记录不一致；已暂停写入和自动备份")
    return verification


def _verify_actual_resources(
    data_root: Path,
    state: dict[str, Any],
    manifest_resources: list[dict[str, Any]],
    owner_sid: str,
) -> None:
    digest = hashlib.sha256(
        json.dumps(
            manifest_resources,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    if digest != state["resource_manifest_sha256"]:
        raise _state_error("资源清单摘要与保护记录不一致；已暂停写入和自动备份")
    if len(manifest_resources) != state["resource_count"]:
        raise _state_error("资源数量与保护记录不一致；已暂停写入和自动备份")
    total = 0
    for entry in manifest_resources:
        try:
            relative = backup_validate.safe_relative_path(entry["path"])
        except backup_validate.BackupValidationError as exc:
            raise _state_error("保护资源路径越界；已暂停写入和自动备份") from exc
        source = data_root.joinpath(*PurePosixPath(relative).parts)
        try:
            with backup_fs.FileLease(source) as lease:
                _validate_safe_file_lease(lease, owner_sid, "受管资源")
                value = _hash_lease(lease, threading.Event())
                size = lease.size
        except backup_fs.BackupPathError as exc:
            raise LocalDatabaseStateError(
                "LOCAL_UPGRADE_SOURCE_DRIFT",
                "升级受管资源缺失或身份变化，已暂停写入和自动备份",
            ) from exc
        if value != entry["sha256"] or size != entry["bytes"]:
            raise LocalDatabaseStateError(
                "LOCAL_UPGRADE_SOURCE_DRIFT",
                "升级受管资源内容或大小发生变化，已暂停写入和自动备份",
            )
        total += size
    if total != state["resource_bytes"]:
        raise _state_error("资源总字节数与保护记录不一致；已暂停写入和自动备份")


def _verify_old_source_complete(
    runtime: Any,
    operation_dir: Path,
    state: dict[str, Any],
    *,
    guard: Any | None,
    owner_sid: str,
) -> Any:
    data_root = _absolute(runtime.data_dir, "数据根")
    _verify_backup_and_manifest_files(data_root, state, owner_sid)
    verification = _verify_package_against_state(
        data_root, operation_dir, state, owner_sid
    )
    _verify_actual_resources(
        data_root, state, verification.manifest["resources"], owner_sid
    )
    backup_path = _resolve_state_path(
        data_root,
        state["pre_d2_backup"]["relative_path"],
        "pre_d2_backup",
        state["operation_id"],
    )
    guard = _guard_for_state(runtime, backup_path, state, guard)
    _active_old_db_matches_state(runtime.db_path, state, guard)
    return guard


def _cleanup_readonly_sidecars(db_path: Path, wal_existed: bool, shm_existed: bool) -> None:
    wal = db_path.with_name(db_path.name + "-wal")
    shm = db_path.with_name(db_path.name + "-shm")
    try:
        if not wal_existed and wal.exists() and wal.stat().st_size == 0:
            wal.unlink()
            if not shm_existed and shm.exists() and shm.stat().st_size == 0:
                shm.unlink()
    except OSError:
        pass


def _verify_post_commit_complete(
    runtime: Any,
    operation_dir: Path,
    state: dict[str, Any],
    *,
    guard: Any,
    config: Any,
    owner_sid: str,
) -> dict[str, Any]:
    # Existing post-COMMIT verification seam and tests depend on this call.
    runtime._verify_committed_upgrade(guard, config)  # noqa: SLF001
    data_root = _absolute(runtime.data_dir, "数据根")
    try:
        _verify_backup_and_manifest_files(data_root, state, owner_sid)
        verification = _verify_package_against_state(
            data_root, operation_dir, state, owner_sid
        )
        _verify_actual_resources(
            data_root, state, verification.manifest["resources"], owner_sid
        )
        work = backup_fs.PrivateWorkArea(operation_dir, "verify")
        work.__enter__()
        target_db = runtime.db_path
        wal = target_db.with_name(target_db.name + "-wal")
        shm = target_db.with_name(target_db.name + "-shm")
        wal_existed = wal.exists()
        shm_existed = shm.exists()
        try:
            try:
                facts = backup_validate.validate_database(
                    target_db,
                    migrate_old=False,
                    require_current=True,
                    scratch_dir=work.path,
                )
            finally:
                _cleanup_readonly_sidecars(
                    target_db, wal_existed, shm_existed
                )
        finally:
            work.cleanup()
        if (
            facts["revision"] != state["target_head"]
            or facts["head_revision"] != state["target_head"]
        ):
            raise _state_error("升级目标头与保护记录不一致；已暂停写入和自动备份")
        return {
            "target_revision": facts["revision"],
            "target_database_sha256": facts["database_sha256"],
            "source_revision": state["source_head"],
            "source_sha256": state["pre_d2_backup"]["sha256"],
            "resource_manifest_sha256": state["resource_manifest_sha256"],
        }
    except LocalDatabaseStateError:
        raise
    except Exception as exc:  # noqa: BLE001 - post-commit refusal preserves pending state
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_PENDING_VERIFY",
            "升级尚未核验，已暂停写入和自动备份",
        ) from exc


def verify_and_mark_migrating(
    operation: UpgradeOperation | Path,
    runtime: Any,
    backup_path: str | Path,
    *,
    guard: Any | None = None,
) -> tuple[Any, Path]:
    """Recheck source/resources/points and persist migrating before txn."""
    operation_dir = (
        operation.operation_dir
        if isinstance(operation, UpgradeOperation)
        else Path(operation)
    )
    data_root = _absolute(runtime.data_dir, "数据根")
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    chain = _load_state_chain(operation_dir, owner_sid=owner_sid)
    state = chain[-1]
    if state["phase"] not in ("protected", "migrating"):
        raise _state_error("升级保护状态当前阶段不允许进入迁移；已停止")
    root_binding = _root_binding(data_root)
    group_binding = _group_binding(data_root, runtime.db_path, root_binding)
    if state["root_binding"] != root_binding or state["group_binding"] != group_binding:
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_RECOVERY_REQUIRED", "升级保护根或活动组绑定不符；已暂停写入和自动备份"
        )
    backup_file = _absolute(backup_path, "pre-D2 备份")
    expected_backup = _resolve_state_path(
        data_root,
        state["pre_d2_backup"]["relative_path"],
        "pre_d2_backup",
        state["operation_id"],
    )
    if os.path.normcase(str(backup_file)) != os.path.normcase(str(expected_backup)):
        raise _state_error("迁移使用的 pre-D2 备份与保护记录不一致；已停止")
    guard = _verify_old_source_complete(
        runtime,
        operation_dir,
        state,
        guard=guard,
        owner_sid=owner_sid,
    )
    runtime.check_database_not_occupied()
    if state["phase"] == "protected":
        state = _append_state(
            operation_dir,
            {},
            "migrating",
            last_verification=None,
            aborted_reason=None,
            owner_sid=owner_sid,
        )
        runtime.upgrade_protection_state = state
    return guard, expected_backup


def record_committed_pending(operation_dir: Path) -> dict[str, Any]:
    """Persist committed_pending_verify after COMMIT and before verification."""
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    chain = _load_state_chain(operation_dir, owner_sid=owner_sid)
    state = chain[-1]
    if state["phase"] != "migrating":
        raise _state_error("升级保护状态不是 migrating，无法记录已提交待复核")
    return _append_state(
        operation_dir,
        {},
        "committed_pending_verify",
        last_verification={"result": "pending"},
        aborted_reason=None,
        owner_sid=owner_sid,
    )


def _persist_verified_state(
    operation_dir: Path,
    runtime: Any,
    state: dict[str, Any],
    verification: dict[str, Any],
    *,
    owner_sid: str,
) -> dict[str, Any]:
    checked_at = _utc_iso()
    marker = {
        "kind": "upg-verified-v1",
        "operation_id": state["operation_id"],
        "root_binding": state["root_binding"],
        "group_binding": state["group_binding"],
        "source_head": state["source_head"],
        "target_head": state["target_head"],
        "source_digest": state["source_digest"],
        "resource_manifest_sha256": state["resource_manifest_sha256"],
        "package_sha256": state["protection_package"]["sha256"],
        "source_sha256": state["pre_d2_backup"]["sha256"],
        "target_database_sha256": verification["target_database_sha256"],
        "checked_at": checked_at,
        "nonce": secrets.token_hex(16),
    }
    marker_bytes = _canonical_bytes(marker) + b"\n"
    marker_sha = hashlib.sha256(marker_bytes).hexdigest()
    _write_marker_file(operation_dir, marker_bytes, owner_sid)
    verified = _append_state(
        operation_dir,
        {},
        "verified",
        last_verification={
            "result": "passed",
            "checked_at": checked_at,
            **verification,
        },
        aborted_reason=None,
        verification_marker_sha256=marker_sha,
        owner_sid=owner_sid,
    )
    runtime.upgrade_protection_state = verified
    return verified


def verify_committed_and_mark_verified(
    operation_dir: Path,
    runtime: Any,
    guard: Any,
    config: Any,
) -> dict[str, Any]:
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    chain = _load_state_chain(operation_dir, owner_sid=owner_sid)
    state = chain[-1]
    if state["phase"] != "committed_pending_verify":
        raise _state_error("升级保护状态不是待复核阶段，拒绝伪造完成状态")
    verification = _verify_post_commit_complete(
        runtime,
        operation_dir,
        state,
        guard=guard,
        config=config,
        owner_sid=owner_sid,
    )
    return _persist_verified_state(
        operation_dir,
        runtime,
        state,
        verification,
        owner_sid=owner_sid,
    )


def _verify_pending_target(
    runtime: Any,
    operation_dir: Path,
    chain: tuple[dict[str, Any], ...],
    state: dict[str, Any],
    *,
    owner_sid: str,
    config: Any,
) -> tuple[dict[str, Any], Any]:
    data_root = _absolute(runtime.data_dir, "数据根")
    backup_path, _manifest = _verify_backup_and_manifest_files(
        data_root, state, owner_sid
    )
    guard = _guard_for_state(runtime, backup_path, state, None)
    if state["phase"] == "migrating":
        state = _append_state(
            operation_dir,
            {},
            "committed_pending_verify",
            last_verification={"result": "pending"},
            aborted_reason=None,
            owner_sid=owner_sid,
        )
    # Full post-commit verification includes target schema/old data/resources.
    verification = _verify_post_commit_complete(
        runtime,
        operation_dir,
        state,
        guard=guard,
        config=config,
        owner_sid=owner_sid,
    )
    verified = _persist_verified_state(
        operation_dir,
        runtime,
        state,
        verification,
        owner_sid=owner_sid,
    )
    return verified, guard


_RESTORE_DB_COMPONENTS = (
    "kindergarten.db",
    "kindergarten.db-wal",
    "kindergarten.db-shm",
    "kindergarten.db-journal",
)


def _int_not_bool(value: Any) -> bool:
    return type(value) is int


def _valid_restore_file_identity(value: Any, *, require_present: bool) -> bool:
    if (
        not isinstance(value, dict)
        or set(value)
        != {"present", "volume", "file_id", "size", "mtime_ns", "sha256", "is_dir"}
    ):
        return False
    if type(value["present"]) is not bool or type(value["is_dir"]) is not bool:
        return False
    if not all(_int_not_bool(value[key]) for key in ("volume", "file_id", "size", "mtime_ns")):
        return False
    if any(value[key] < 0 for key in ("volume", "file_id", "size")):
        return False
    if not isinstance(value["sha256"], str):
        return False
    if value["present"]:
        if value["is_dir"] or not _HEX64.fullmatch(value["sha256"]):
            return False
        return True
    if require_present:
        return False
    return (
        value["volume"] == 0
        and value["file_id"] == 0
        and value["size"] == 0
        and value["mtime_ns"] == 0
        and value["sha256"] == ""
        and value["is_dir"] is False
    )


def _valid_restore_assets_manifest(value: Any) -> bool:
    if (
        not isinstance(value, dict)
        or set(value) != {"present", "root_identity", "entries", "digest"}
    ):
        return False
    if type(value["present"]) is not bool:
        return False
    if not isinstance(value["digest"], str) or not _HEX64.fullmatch(value["digest"]):
        return False
    root = value["root_identity"]
    entries = value["entries"]
    if value["present"]:
        if (
            not isinstance(root, list)
            or len(root) != 2
            or not all(_int_not_bool(item) and item >= 0 for item in root)
        ):
            return False
    else:
        if root is not None:
            return False
        if entries != []:
            return False
    if not isinstance(entries, list) or len(entries) > 1_000_000:
        return False
    for item in entries:
        if not isinstance(item, dict):
            return False
        kind = item.get("kind")
        path = item.get("path")
        ident = item.get("identity")
        if kind not in ("file", "dir", "link", "opaque"):
            return False
        if (
            not isinstance(path, str)
            or not path
            or "\\" in path
            or path.startswith("/")
            or "\x00" in path
            or ".." in path.split("/")
            or any(part in ("", ".") for part in path.split("/"))
        ):
            return False
        if (
            not isinstance(ident, list)
            or len(ident) != 2
            or not all(_int_not_bool(item) for item in ident)
        ):
            return False
        if kind == "file":
            if (
                not _int_not_bool(item.get("size"))
                or item["size"] < 0
                or not isinstance(item.get("sha256"), str)
                or not _HEX64.fullmatch(item["sha256"])
            ):
                return False
    return True


def _valid_restore_old_group(group: Any) -> bool:
    if not isinstance(group, dict) or set(group) != {"db", "assets"}:
        return False
    db = group["db"]
    if not isinstance(db, dict) or set(db) != set(_RESTORE_DB_COMPONENTS):
        return False
    for name in _RESTORE_DB_COMPONENTS:
        if not _valid_restore_file_identity(
            db[name], require_present=(name == "kindergarten.db")
        ):
            return False
    return _valid_restore_assets_manifest(group["assets"])


def _valid_restore_new_group(group: Any) -> bool:
    if not isinstance(group, dict) or set(group) != {"db", "assets"}:
        return False
    if not _valid_restore_file_identity(group["db"], require_present=True):
        return False
    return _valid_restore_assets_manifest(group["assets"])


def _same_restore_identity(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if bool(left.get("present")) != bool(right.get("present")):
        return False
    if not left.get("present"):
        return True
    return (
        left.get("volume") == right.get("volume")
        and left.get("file_id") == right.get("file_id")
        and left.get("size") == right.get("size")
        and left.get("sha256") == right.get("sha256")
    )


def preflight_restore_upgrade_same_group(
    runtime: Any, restore_info: dict[str, Any]
) -> None:
    """Read-only coordination before restore recovery may move/clear files.

    If an unresolved upgrade operation coexists with an active non-terminal
    restore journal, refuse before any restore mutation unless the journal has
    real, valid old/new group manifests proving the same current active group.
    Terminal receipts/journals are not unresolved restores.
    """
    if restore_info.get("receipt") is not None:
        return
    journal = restore_info.get("journal") or {}
    if not isinstance(journal, dict):
        return
    if journal.get("terminal") is True or journal.get("phase") == "terminal":
        return
    data_root = _absolute(runtime.data_dir, "数据根")
    backup_dir = data_root / MIGRATION_BACKUP_DIR
    if not backup_dir.exists():
        return
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    root_binding = _root_binding(data_root)
    group_binding = _group_binding(data_root, runtime.db_path, root_binding)
    operations = _list_operation_dirs(
        data_root,
        root_binding=root_binding,
        group_binding=group_binding,
        owner_sid=owner_sid,
    )
    unresolved = [
        (op_dir, chain, state)
        for op_dir, chain, state in operations
        if state["phase"] not in _TERMINAL_PHASES
    ]
    if not unresolved:
        return
    if len(unresolved) > 1:
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_RECOVERY_REQUIRED",
            "存在多份未决升级保护记录；已暂停写入和自动备份",
        )
    conflict = LocalDatabaseStateError(
        "LOCAL_RESTORE_RECOVERY_REQUIRED",
        "恢复记录与升级保护记录无法证明为同一活动组；已保留全部记录并暂停写入和自动备份",
    )
    paths = restore_info.get("paths")
    if paths is None:
        raise conflict
    old = journal.get("old") or {}
    new = journal.get("new") or {}
    # Pre-live-change or malformed journals with no real old/new group
    # manifests cannot prove same-group coexistence.
    if not _valid_restore_old_group(old) or not _valid_restore_new_group(new):
        raise conflict
    from app.local import restore_fs, restore_group

    try:
        live_db = restore_fs.file_identity(
            restore_group.live_db_path(paths, "kindergarten.db")
        ).as_dict()
        old_db_live = _same_restore_identity(
            live_db, old["db"]["kindergarten.db"]
        )
        new_db_live = _same_restore_identity(live_db, new["db"])
        if old_db_live and new_db_live:
            raise conflict
        live_assets = restore_group.live_assets_path(paths)
        if live_assets.exists():
            old_assets_live = False
            new_assets_live = False
            try:
                restore_fs.verify_tree(
                    live_assets,
                    old["assets"],
                    strict_regular=False,
                    compare_identity=True,
                )
                old_assets_live = True
            except Exception:  # noqa: BLE001 - not a live match
                pass
            try:
                restore_fs.verify_tree(
                    live_assets,
                    new["assets"],
                    strict_regular=True,
                    compare_identity=True,
                )
                new_assets_live = True
            except Exception:  # noqa: BLE001 - not a live match
                pass
            if old_assets_live and new_assets_live:
                raise conflict
        live = restore_group.live_group_state(paths, old, new)
    except LocalDatabaseStateError:
        raise
    except Exception as exc:  # noqa: BLE001 - unprovable group is refusal
        raise conflict from exc
    old_live = bool(live.get("old_live"))
    new_live = bool(live.get("new_live"))
    if old_live == new_live:
        raise conflict


def _safe_operation_package_paths(
    runtime: Any, operation_dir: Path | None = None
) -> tuple[str, str]:
    data_root = Path(runtime.data_dir)
    backup_dir = data_root / MIGRATION_BACKUP_DIR
    op_name: str | None = None
    if operation_dir is not None:
        try:
            resolved_parent = backup_dir.resolve()
            resolved_op = Path(operation_dir).resolve()
            if resolved_op.parent == resolved_parent and _OPERATION_ID.fullmatch(
                resolved_op.name
            ):
                op_name = resolved_op.name
        except Exception:  # noqa: BLE001 - fallback below
            op_name = None
    if op_name is None:
        try:
            if backup_dir.is_dir():
                names = sorted(
                    name
                    for name in os.listdir(backup_fs.extended(backup_dir))
                    if _OPERATION_ID.fullmatch(name)
                    and (backup_dir / name).is_dir()
                )
                # Prefer an unresolved operation when one exists.
                unresolved_names = []
                for name in names:
                    phases = sorted((backup_dir / name).glob("state-*.json"))
                    phase = None
                    if phases:
                        match = _STATE_FILE_RE.fullmatch(phases[-1].name)
                        if match is not None:
                            phase = match.group(2)
                    if phase not in _TERMINAL_PHASES:
                        unresolved_names.append(name)
                if unresolved_names:
                    op_name = unresolved_names[-1]
                elif names:
                    op_name = names[-1]
        except Exception:  # noqa: BLE001 - display fallback
            op_name = None
    if op_name is not None:
        rel = f"{MIGRATION_BACKUP_DIR}/{op_name}"
        return rel, f"{rel}/{PACKAGE_FILENAME}"
    rel = MIGRATION_BACKUP_DIR
    return rel, f"{rel}/<操作号>/{PACKAGE_FILENAME}"


def attach_prepare_failure_context(
    runtime: Any,
    exc: BaseException,
    *,
    committed: bool = False,
    operation_dir: Path | None = None,
    inspection: Any | None = None,
) -> None:
    """Attach truthful host status to the original prepare exception.

    Never replaces the exception type/message/cause.  The host uses this
    context to distinguish confirmed pre-upgrade failures from committed or
    unverifiable maintenance states.
    """
    code = getattr(exc, "code", None)
    code = code if isinstance(code, str) else ""
    data_root = Path(runtime.data_dir)
    backup_dir = data_root / MIGRATION_BACKUP_DIR
    phase = None
    has_unresolved_operation = False
    try:
        if operation_dir is not None:
            op_files = sorted(Path(operation_dir).glob("state-*.json"))
            if op_files:
                match = _STATE_FILE_RE.fullmatch(op_files[-1].name)
                if match is not None:
                    phase = match.group(2)
            has_unresolved_operation = phase not in _TERMINAL_PHASES
        if backup_dir.is_dir():
            for name in os.listdir(backup_fs.extended(backup_dir)):
                if not _OPERATION_ID.fullmatch(name) or not (backup_dir / name).is_dir():
                    continue
                op_phase = None
                op_files = sorted((backup_dir / name).glob("state-*.json"))
                if op_files:
                    match = _STATE_FILE_RE.fullmatch(op_files[-1].name)
                    if match is not None:
                        op_phase = match.group(2)
                if op_phase not in _TERMINAL_PHASES:
                    has_unresolved_operation = True
                    if operation_dir is None or not _OPERATION_ID.fullmatch(
                        Path(operation_dir).name
                    ):
                        operation_dir = backup_dir / name
                        phase = op_phase
    except Exception:  # noqa: BLE001 - context best effort, preserve original
        pass
    state = getattr(inspection, "state", None)
    current_phase = phase
    old_usable = False
    kind = None
    if committed:
        kind = "pending_verify"
    elif code == "UPGRADE_PROTECTION_DECLINED":
        kind = "declined"
        old_usable = True
    elif code.startswith("UPGRADE_PROTECTION_"):
        if state == "upgrade" and current_phase in (None, "intent", "protected"):
            kind = "pre_upgrade_protection_failed"
            old_usable = True
        elif has_unresolved_operation or state == "current":
            kind = "pending_verify"
        else:
            kind = "closed_unknown"
    elif state == "current" and has_unresolved_operation:
        kind = "pending_verify"
    elif (
        code.startswith("LOCAL_UPGRADE_")
        or code == "LOCAL_STORAGE_ERROR"
        or code == "LOCAL_DB_MIGRATION_FAILED"
        or has_unresolved_operation
    ):
        kind = "closed_unknown"
    if kind is None:
        return
    op_rel, package_rel = _safe_operation_package_paths(runtime, operation_dir)
    context = {
        "kind": kind,
        "old_version_usable": bool(old_usable),
        "committed": bool(committed or kind == "pending_verify"),
        "phase": current_phase,
        "operation_relative_path": op_rel,
        "package_relative_path": package_rel,
        "code": code,
    }
    try:
        setattr(exc, "kgm_upgrade_host", context)
    except Exception:  # noqa: BLE001 - preserve original exception regardless
        pass


def resolve_upgrade_protection(
    runtime: Any,
    inspection: Any,
    config: Any,
) -> UpgradeResolution:
    """Scan persisted upgrade operations before empty/current fast paths.

    Returns action in:
      none | verified_current | intent_aborted |
      resume_protected | resume_migrating_old
    Pending verification is completed inside this call before verified_current.
    """
    data_root = _absolute(runtime.data_dir, "数据根")
    owner_sid = credentials._current_user_sid()  # noqa: SLF001
    backup_dir = data_root / MIGRATION_BACKUP_DIR
    if not backup_dir.exists():
        return UpgradeResolution("none")
    root_binding = _root_binding(data_root)
    group_binding = _group_binding(data_root, runtime.db_path, root_binding)
    operations = _list_operation_dirs(
        data_root,
        root_binding=root_binding,
        group_binding=group_binding,
        owner_sid=owner_sid,
    )
    if not operations:
        return UpgradeResolution("none")
    unresolved = [
        (op_dir, chain, state)
        for op_dir, chain, state in operations
        if state["phase"] not in _TERMINAL_PHASES
    ]
    if len(unresolved) > 1:
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_RECOVERY_REQUIRED",
            "存在多份未决升级保护记录；已暂停写入和自动备份",
        )
    if not unresolved:
        if not any(state["phase"] == "verified" for _, _, state in operations):
            return UpgradeResolution("none")
        # Terminal verified evidence is traceable but never constrains a later
        # legal group switch or a new old-head upgrade.
        if inspection.state == "upgrade":
            return UpgradeResolution("none")
        return UpgradeResolution("verified_current")
    operation_dir, chain, state = unresolved[0]
    phase = state["phase"]
    if phase == "intent":
        if (
            inspection.state != "upgrade"
            or inspection.current_revision != state["source_head"]
        ):
            raise LocalDatabaseStateError(
                "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                "升级前保护未完成且数据库头不符；已暂停写入和自动备份",
            )
        _append_state(
            operation_dir,
            {},
            "aborted",
            last_verification=None,
            aborted_reason="interrupted_before_protected",
            owner_sid=owner_sid,
        )
        return UpgradeResolution("intent_aborted")
    if phase == "protected":
        if (
            inspection.state != "upgrade"
            or inspection.current_revision != state["source_head"]
        ):
            raise LocalDatabaseStateError(
                "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                "升级保护已就绪但数据库头不符；已暂停写入和自动备份",
            )
        guard = _verify_old_source_complete(
            runtime,
            operation_dir,
            state,
            guard=None,
            owner_sid=owner_sid,
        )
        backup_path = _resolve_state_path(
            data_root,
            state["pre_d2_backup"]["relative_path"],
            "pre_d2_backup",
            state["operation_id"],
        )
        return UpgradeResolution(
            "resume_protected",
            operation_dir=operation_dir,
            backup_path=backup_path,
            guard=guard,
            state=state,
            chain=chain,
        )
    if phase == "migrating":
        if (
            inspection.state == "upgrade"
            and inspection.current_revision == state["source_head"]
        ):
            guard = _verify_old_source_complete(
                runtime,
                operation_dir,
                state,
                guard=None,
                owner_sid=owner_sid,
            )
            backup_path = _resolve_state_path(
                data_root,
                state["pre_d2_backup"]["relative_path"],
                "pre_d2_backup",
                state["operation_id"],
            )
            return UpgradeResolution(
                "resume_migrating_old",
                operation_dir=operation_dir,
                backup_path=backup_path,
                guard=guard,
                state=state,
                chain=chain,
            )
        if (
            inspection.state == "current"
            and inspection.current_revision == state["target_head"]
        ):
            verified, guard = _verify_pending_target(
                runtime,
                operation_dir,
                chain,
                state,
                owner_sid=owner_sid,
                config=config,
            )
            return UpgradeResolution(
                "verified_current",
                operation_dir=operation_dir,
                guard=guard,
                state=verified,
                chain=chain + (verified,),
            )
        raise LocalDatabaseStateError(
            "LOCAL_UPGRADE_RECOVERY_REQUIRED",
            "升级迁移阶段与实际数据库头不符；已暂停写入和自动备份",
        )
    if phase == "committed_pending_verify":
        if (
            inspection.state != "current"
            or inspection.current_revision != state["target_head"]
        ):
            raise LocalDatabaseStateError(
                "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                "升级待复核阶段与实际数据库头不符；已暂停写入和自动备份",
            )
        verified, guard = _verify_pending_target(
            runtime,
            operation_dir,
            chain,
            state,
            owner_sid=owner_sid,
            config=config,
        )
        return UpgradeResolution(
            "verified_current",
            operation_dir=operation_dir,
            guard=guard,
            state=verified,
            chain=chain + (verified,),
        )
    raise LocalDatabaseStateError(
        "LOCAL_UPGRADE_RECOVERY_REQUIRED",
        "升级保护状态阶段不合法；已暂停写入和自动备份",
    )
