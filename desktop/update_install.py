"""D3-U U2 install plan, authorization and result records.

The page never supplies a URL, path, PID, command or digest.  The old host
builds a plan from the already verified U1 package, binds it to one close
generation, and starts a small updater helper.  The helper independently
re-verifies the signed metadata and the original ZIP before touching the
program directory.  A later ordinary close can never revive a revoked plan.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import update_paths
from update_fs import (
    PathSafetyError,
    ensure_safe_path,
    ensure_safe_tree,
    has_multiple_hard_links,
)
from update_identity import (
    AppIdentity,
    helper_preview_capabilities,
    helper_supports_target_version,
    version_key,
)
from update_manifest import (
    MAX_PACKAGE_BYTES,
    ManifestError,
    UpdateManifest,
    parse_signed_manifest,
    strict_json_loads,
    verify_package_zip,
)
from update_process import (
    InstallLockError,
    ProcessIdentity,
    current_process_identity,
    identity_from_dict,
    probe_file_not_occupied,
    process_identity,
    process_matches,
    wait_for_process_exit,
)
from update_trust import ReleaseConfigError, ReleaseSource, load_release_source

PLAN_SCHEMA = 1
AUTH_SCHEMA = 1
RECEIPT_SCHEMA = 1
RESULT_SCHEMA = 1
PLAN_ENV = "KGM_UPDATE_PLAN_FILE"
READY_ENV = "KGM_UPDATE_READY_FILE"
DEFAULT_HELPER_NAME = "KindergartenManagerUpdater.exe"
DEFAULT_AUTH_TIMEOUT = 300.0
DEFAULT_OLD_EXIT_TIMEOUT = 60.0
DEFAULT_READY_TIMEOUT = 120.0
ARM_GRACE_SECONDS = 5.0


class InstallPlanError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


_RECORD_TIME_LIMIT = 40
_RECORD_MIN_YEAR = 2000
_RECORD_MAX_YEAR = 2100
_PLAN_ID_LENGTH = 32
_PLAN_ID_CHARS = frozenset("0123456789abcdef")


def _bounded_record_time(value: object) -> datetime | None:
    """Parse a bounded, timezone-aware ISO-8601 result time."""
    if not isinstance(value, str) or not value or len(value) > _RECORD_TIME_LIMIT:
        return None
    text = value
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    try:
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        parsed = parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None
    if not (_RECORD_MIN_YEAR <= parsed.year <= _RECORD_MAX_YEAR):
        return None
    return parsed


def _safe_plan_id(value: object) -> str | None:
    """Only the production uuid4().hex shape may reach the public digest."""
    if not isinstance(value, str) or len(value) != _PLAN_ID_LENGTH:
        return None
    if any(char not in _PLAN_ID_CHARS for char in value):
        return None
    return value


def _same_path(left: Path, right: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(
            os.path.abspath(str(right))
        )
    except (OSError, TypeError, ValueError):
        return False


_ACTUAL_IDENTITY_FIELDS = (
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


def _safety_version_key(value: object):
    try:
        return version_key(value)
    except (TypeError, ValueError):
        return None


def _safe_failure_code(value: object) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 80:
        return None
    if not value.isascii() or not value.isupper():
        return None
    if not all(char.isalnum() or char == "_" for char in value):
        return None
    return value


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    """Write a private JSON record atomically; never overwrite a directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode(
        "utf-8"
    )
    try:
        with tmp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _safe_json(path: Path) -> dict[str, Any]:
    try:
        data = strict_json_loads(path.read_bytes(), package=True)
    except (OSError, ManifestError) as exc:
        raise InstallPlanError("INSTALL_RECORD_INVALID", "安装记录无法读取") from exc
    if not isinstance(data, dict):
        raise InstallPlanError("INSTALL_RECORD_INVALID", "安装记录不是对象")
    return data


def valid_success_receipt(plan: InstallPlan, result: dict[str, Any]) -> bool:
    """Whether one persisted result carries a complete success receipt."""
    receipt = result.get("receipt")
    if not isinstance(receipt, dict):
        return False
    target = plan.target
    checks = (
        ("schema_version", RECEIPT_SCHEMA),
        ("plan_id", plan.plan_id),
        ("nonce", plan.nonce),
        ("version", target.get("version")),
        ("build_id", target.get("build_id")),
        ("app_id", target.get("app_id")),
        ("package_format", target.get("package_format")),
        ("database_revision", target.get("database_revision")),
    )
    if any(receipt.get(key) != value for key, value in checks):
        return False
    if (
        receipt.get("runtime_ready") is not True
        or receipt.get("service_ready") is not True
        or receipt.get("page_ready") is not True
    ):
        return False
    try:
        if Path(str(receipt.get("data_dir"))).resolve() != Path(plan.data_dir).resolve():
            return False
        if Path(str(receipt.get("credential_root"))).resolve() != Path(
            plan.credential_root
        ).resolve():
            return False
    except (OSError, TypeError):
        return False
    return (
        isinstance(receipt.get("pid"), int)
        and not isinstance(receipt.get("pid"), bool)
        and receipt.get("pid") > 0
        and isinstance(receipt.get("creation_time"), int)
        and not isinstance(receipt.get("creation_time"), bool)
        and receipt.get("creation_time") > 0
    )


def _same_volume(left: Path, right: Path) -> bool:
    left_drive = os.path.splitdrive(str(left.absolute()))[0].casefold()
    right_drive = os.path.splitdrive(str(right.absolute()))[0].casefold()
    if not left_drive or not right_drive:
        return False
    return left_drive == right_drive


def _overlaps(left: Path, right: Path) -> bool:
    try:
        a = left.resolve(strict=False)
        b = right.resolve(strict=False)
    except OSError:
        return True
    return a == b or a in b.parents or b in a.parents


def _assert_separate(paths: list[tuple[str, Path]], *, data: Path, credential: Path) -> None:
    for label, path in paths:
        if _overlaps(path, data) or _overlaps(path, credential):
            raise InstallPlanError(
                "INSTALL_PATH_OVERLAP",
                f"{label}不得与数据或凭据根重叠",
            )


@dataclass(frozen=True)
class InstallPlan:
    schema_version: int
    plan_id: str
    nonce: str
    created_at: str
    current: dict[str, Any]
    target: dict[str, Any]
    old_process: dict[str, Any]
    data_dir: str
    credential_root: str
    install_root: str
    install_app_dir: str
    backup_dir: str
    state_dir: str
    staging_dir: str
    package_zip: str
    metadata_path: str
    release_config: str
    helper_path: str
    new_app_path: str
    new_app_command: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def plan_path(self) -> Path:
        return Path(self.state_dir) / "install-plan.json"

    @property
    def auth_path(self) -> Path:
        return Path(self.state_dir) / "authorization.json"

    @property
    def ready_path(self) -> Path:
        return Path(self.state_dir) / "ready.json"

    @property
    def result_path(self) -> Path:
        return Path(self.state_dir) / "install-result.json"

    @property
    def phases_dir(self) -> Path:
        return Path(self.state_dir) / "phases"

    @property
    def helper_process_path(self) -> Path:
        return Path(self.state_dir) / "helper-process.json"


def managed_helper_trust_error(
    helper_path: str | Path,
    app_source: ReleaseSource | None,
) -> str | None:
    """Return a bounded reason when the independent helper cannot verify.

    The host may only advertise in-app installation when the updater's own
    fixed ``update_release.json`` is present, is a valid GitHub source and
    carries the same embedded public keys as the running application.  The
    helper deliberately never trusts the plan's config path, so a helper
    installed without its trust file would otherwise accept a download and
    then fail after the old window has closed.  ``None`` means the helper is
    ready; the caller may still refuse install for layout/identity reasons.
    """
    helper = Path(helper_path)
    config = helper.parent / "update_release.json"
    try:
        ensure_safe_path(helper)
        ensure_safe_path(config)
    except PathSafetyError:
        return "UPDATE_INSTALL_HELPER_UNCONFIGURED"
    if not config.is_file():
        return "UPDATE_INSTALL_HELPER_UNCONFIGURED"
    try:
        helper_source = load_release_source(config)
    except (OSError, ValueError, ReleaseConfigError):
        return "UPDATE_INSTALL_HELPER_UNCONFIGURED"
    if (
        helper_source is None
        or helper_source.provider != "github"
        or not helper_source.public_keys
    ):
        return "UPDATE_INSTALL_HELPER_UNCONFIGURED"
    if app_source is None or not app_source.public_keys:
        return "UPDATE_INSTALL_APP_TRUST_UNCONFIGURED"
    if helper_source.public_keys != app_source.public_keys:
        return "UPDATE_INSTALL_HELPER_TRUST_MISMATCH"
    return None


def _read_helper_version(helper_path: str | Path) -> str | None:
    """Read the installed helper's PE FileVersion, or ``None`` if unreadable."""
    try:
        from build_version_info import read_version_info

        strings = read_version_info(Path(helper_path))["strings"]
        value = strings.get("FileVersion")
        return value if isinstance(value, str) and value else None
    except Exception:  # noqa: BLE001 - an unreadable helper is not trusted
        return None


def helper_target_error(
    helper_version: str | None, target_version: str
) -> str | None:
    """Refuse a target whose version grammar the installed helper predates.

    Signatures, channels and package digests remain checked by the helper.
    This only prevents a known-failing handoff.  A stable 1.0.1 helper knows
    only ``listening-test``; the 1.0.1-test.20261208 helper added ``test.N``
    and eight-digit dates but not ``vK``; 1.0.2+ helpers know all current
    names.  Unknown/unreadable helper versions are not refused here.
    """
    supported = helper_supports_target_version(helper_version, target_version)
    if supported is False:
        return "UPDATE_INSTALL_HELPER_TOO_OLD"
    return None


def _target_from_manifest(manifest: UpdateManifest) -> dict[str, Any]:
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
        "supported_source_revisions": list(manifest.supported_source_revisions),
        "key_id": manifest.key_id,
    }


def build_install_plan(
    *,
    identity: AppIdentity,
    manifest: UpdateManifest,
    metadata_raw: bytes,
    staging_dir: str | Path,
    package_zip: str | Path,
    data_dir: str | Path,
    credential_root: str | Path,
    install_root: str | Path | None = None,
    app_dir: str | Path | None = None,
    helper_command: list[str] | None = None,
    release_config: str | Path | None = None,
    old_process: ProcessIdentity | None = None,
    new_app_command: list[str] | None = None,
    test_only: bool = False,
) -> InstallPlan:
    """Create and persist a fresh plan from already U1-verified inputs."""
    data = Path(data_dir)
    credential = Path(credential_root)
    staging = Path(staging_dir)
    archive = Path(package_zip)
    install = Path(install_root) if install_root is not None else update_paths.install_root()
    app = Path(app_dir) if app_dir is not None else update_paths.install_app_dir()
    state_root = install / "install-state"
    backup_root = install / "backups"
    plan_id = uuid.uuid4().hex
    nonce = secrets.token_urlsafe(32)
    state_dir = state_root / plan_id
    backup_dir = backup_root / plan_id
    try:
        ensure_safe_path(staging)
        ensure_safe_path(archive)
        ensure_safe_path(install)
        ensure_safe_path(state_dir)
        ensure_safe_path(backup_dir)
    except PathSafetyError as exc:
        raise InstallPlanError("INSTALL_PATH_UNSAFE", str(exc)) from exc
    if not staging.is_dir():
        raise InstallPlanError("INSTALL_STAGING_MISSING", "更新暂存目录不存在")
    if not archive.is_file() or archive.stat().st_size != manifest.package_size:
        raise InstallPlanError("INSTALL_PACKAGE_MISMATCH", "原 ZIP 大小不符")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != manifest.package_sha256:
        raise InstallPlanError("INSTALL_PACKAGE_MISMATCH", "原 ZIP 摘要不符")
    if not _same_volume(staging, install):
        raise InstallPlanError("INSTALL_VOLUME_MISMATCH", "暂存与程序目录不在同一卷")
    _assert_separate(
        [("暂存目录", staging), ("程序目录", install), ("程序", app)],
        data=data,
        credential=credential,
    )
    if _overlaps(app, install / "updater"):
        raise InstallPlanError("INSTALL_HELPER_IN_APP", "更新器不得位于待切换程序目录")
    if helper_command is None:
        candidate = install / "updater" / DEFAULT_HELPER_NAME
        helper_command = [str(candidate)]
    helper = Path(helper_command[0])
    if not test_only:
        expected_app = install / "app"
        expected_helper = install / "updater" / DEFAULT_HELPER_NAME
        expected_staging = install / update_paths.UPDATES_DIR_NAME / update_paths.STAGING_DIR_NAME
        if app.resolve() != expected_app.resolve():
            raise InstallPlanError(
                "INSTALL_PRODUCT_LAYOUT", "程序目录不是受管布局的 app 目录"
            )
        if helper.resolve() != expected_helper.resolve():
            raise InstallPlanError(
                "INSTALL_PRODUCT_LAYOUT", "更新器不是受管布局的固定入口"
            )
        if staging.resolve() != expected_staging.resolve() and (
            expected_staging.resolve() not in staging.resolve().parents
        ):
            raise InstallPlanError(
                "INSTALL_PRODUCT_LAYOUT", "暂存目录不是受管布局的同卷暂存目录"
            )
        if update_paths.resolve_install_root(app) != install.resolve():
            raise InstallPlanError(
                "INSTALL_PRODUCT_LAYOUT", "程序目录不在安装注册根"
            )
        if not helper.is_file():
            raise InstallPlanError("INSTALL_HELPER_MISSING", "独立更新器不存在")
        try:
            if has_multiple_hard_links(helper):
                raise InstallPlanError(
                    "INSTALL_PRODUCT_LAYOUT", "独立更新器存在硬链接"
                )
        except PathSafetyError as exc:
            raise InstallPlanError(
                "INSTALL_PRODUCT_LAYOUT", "无法核对独立更新器链接属性"
            ) from exc
        if _overlaps(helper, app):
            raise InstallPlanError("INSTALL_HELPER_IN_APP", "更新器不得位于待切换程序目录")
    old = old_process or current_process_identity()
    new_command = list(new_app_command or [])
    if new_command and not test_only:
        raise InstallPlanError("INSTALL_TEST_COMMAND", "产品安装计划不接受测试命令")
    plan = InstallPlan(
        schema_version=PLAN_SCHEMA,
        plan_id=plan_id,
        nonce=nonce,
        created_at=_now(),
        current=identity.as_dict(),
        target=_target_from_manifest(manifest),
        old_process=old.as_dict(),
        data_dir=str(data.absolute()),
        credential_root=str(credential.absolute()),
        install_root=str(install.absolute()),
        install_app_dir=str(app.absolute()),
        backup_dir=str(backup_dir.absolute()),
        state_dir=str(state_dir.absolute()),
        staging_dir=str(staging.absolute()),
        package_zip=str(archive.absolute()),
        metadata_path=str((state_dir / "update_metadata.json").absolute()),
        release_config=str(Path(release_config).absolute()) if release_config else "",
        helper_path=str(helper.absolute()),
        new_app_path=str((app / manifest.executable).absolute()),
        new_app_command=new_command,
    )
    state_dir.mkdir(parents=True, exist_ok=False)
    backup_dir.parent.mkdir(parents=True, exist_ok=True)
    _atomic_json(state_dir / "update_metadata.json", {"raw": metadata_raw.decode("utf-8")})
    _atomic_json(plan.plan_path, plan.as_dict())
    write_authorization(
        plan,
        state="pending",
        close_request_id=None,
        close_generation=None,
    )
    return plan


def load_plan(path: str | Path) -> InstallPlan:
    raw = _safe_json(Path(path))
    if raw.get("schema_version") != PLAN_SCHEMA:
        raise InstallPlanError("INSTALL_PLAN_INVALID", "安装计划 schema 不支持")
    required = {
        "schema_version",
        "plan_id",
        "nonce",
        "created_at",
        "current",
        "target",
        "old_process",
        "data_dir",
        "credential_root",
        "install_root",
        "install_app_dir",
        "backup_dir",
        "state_dir",
        "staging_dir",
        "package_zip",
        "metadata_path",
        "release_config",
        "helper_path",
        "new_app_path",
        "new_app_command",
    }
    if set(raw) != required:
        raise InstallPlanError("INSTALL_PLAN_INVALID", "安装计划字段不合法")
    if not all(isinstance(raw.get(key), str) and raw.get(key) for key in (
        "plan_id",
        "nonce",
        "created_at",
        "data_dir",
        "credential_root",
        "install_root",
        "install_app_dir",
        "backup_dir",
        "state_dir",
        "staging_dir",
        "package_zip",
        "metadata_path",
        "helper_path",
        "new_app_path",
    )):
        raise InstallPlanError("INSTALL_PLAN_INVALID", "安装计划路径字段为空")
    if not isinstance(raw.get("new_app_command"), list):
        raise InstallPlanError("INSTALL_PLAN_INVALID", "安装命令不合法")
    return InstallPlan(**raw)


def write_authorization(
    plan: InstallPlan,
    *,
    state: str,
    close_request_id: str | None,
    close_generation: int | None,
    reason: str | None = None,
) -> None:
    if state not in ("pending", "authorized", "revoked"):
        raise InstallPlanError("INSTALL_AUTH_INVALID", "授权状态不合法")
    _atomic_json(
        plan.auth_path,
        {
            "schema_version": AUTH_SCHEMA,
            "plan_id": plan.plan_id,
            "nonce": plan.nonce,
            "state": state,
            "close_request_id": close_request_id,
            "close_generation": close_generation,
            "reason": reason,
            "updated_at": _now(),
        },
    )


def read_authorization(plan: InstallPlan) -> dict[str, Any]:
    data = _safe_json(plan.auth_path)
    if (
        data.get("schema_version") != AUTH_SCHEMA
        or data.get("plan_id") != plan.plan_id
        or data.get("nonce") != plan.nonce
        or data.get("state") not in ("pending", "authorized", "revoked")
    ):
        raise InstallPlanError("INSTALL_AUTH_INVALID", "安装授权记录不匹配")
    return data


def _append_phase(plan: InstallPlan, phase: str, **details: Any) -> None:
    """Append one phase as its own file.

    Multiple helpers/recorders may operate on the same plan; a shared JSON
    read-modify-replace would lose one writer's records.  A unique immutable
    file per record is cross-process safe.
    """
    directory = plan.phases_dir
    directory.mkdir(parents=True, exist_ok=True)
    name = (
        f"{time.time_ns():020d}-{os.getpid()}-"
        f"{secrets.token_hex(6)}.json"
    )
    _atomic_json(
        directory / name,
        {"at": _now(), "phase": phase, **details},
    )


def read_phases_at(directory: Path) -> list[dict[str, Any]]:
    if not directory.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            value = strict_json_loads(path.read_bytes(), package=True)
        except (OSError, ManifestError) as exc:
            raise InstallPlanError(
                "INSTALL_PHASE_RECORD_INVALID", "安装阶段记录损坏"
            ) from exc
        if not isinstance(value, dict) or not isinstance(value.get("phase"), str):
            raise InstallPlanError(
                "INSTALL_PHASE_RECORD_INVALID", "安装阶段记录不合法"
            )
        records.append(value)
    return records


def read_phases(plan: InstallPlan) -> list[dict[str, Any]]:
    """Read every complete phase record; a corrupt record is not discarded."""
    return read_phases_at(plan.phases_dir)


def write_result(plan: InstallPlan, status: str, code: str | None = None, **details: Any) -> dict[str, Any]:
    if status not in ("success", "failed", "unknown", "revoked"):
        raise InstallPlanError("INSTALL_RESULT_INVALID", "安装结果状态不合法")
    value = {
        "schema_version": RESULT_SCHEMA,
        "plan_id": plan.plan_id,
        "nonce": plan.nonce,
        "status": status,
        "code": code,
        "updated_at": _now(),
        **details,
    }
    _atomic_json(plan.result_path, value)
    return value


def read_result(plan: InstallPlan) -> dict[str, Any] | None:
    if not plan.result_path.is_file():
        return None
    try:
        data = _safe_json(plan.result_path)
    except InstallPlanError:
        return None
    if data.get("schema_version") != RESULT_SCHEMA:
        return None
    return data


def _failure_summary(
    plan: InstallPlan, result: dict[str, Any]
) -> tuple[datetime, dict[str, Any]] | None:
    """Build the bounded frontend digest for one verified failed record."""
    plan_id = _safe_plan_id(plan.plan_id)
    code = _safe_failure_code(result.get("code"))
    target = plan.target if isinstance(plan.target, dict) else None
    target_version = target.get("version") if isinstance(target, dict) else None
    updated_at = result.get("updated_at")
    parsed = _bounded_record_time(updated_at)
    if (
        plan_id is None
        or code is None
        or not isinstance(target_version, str)
        or _safety_version_key(target_version) is None
        or parsed is None
    ):
        return None
    summary = {
        "plan_id": plan_id,
        "target_version": target_version,
        "status": "failed",
        "code": code,
        "updated_at": updated_at,
    }
    return parsed, summary


def write_helper_process(plan: InstallPlan, identity: ProcessIdentity | None = None) -> None:
    identity = identity or current_process_identity()
    _atomic_json(
        plan.helper_process_path,
        {
            "schema_version": 1,
            "plan_id": plan.plan_id,
            "nonce": plan.nonce,
            "pid": identity.pid,
            "creation_time": identity.creation_time,
            "executable": identity.executable,
        },
    )


def read_launch_plan_from_env() -> InstallPlan | None:
    value = os.environ.get(PLAN_ENV)
    if not value:
        return None
    return load_plan(value)


STARTUP_STAGE_FILE_NAME = "startup-stage.json"
STARTUP_STAGES = frozenset(
    {
        "webview2_check",
        "runtime_prepare",
        "identity_check",
        "service_prepare",
        "service_start",
        "window_create",
        "window_start",
        "ready_confirmed",
    }
)


def _diagnostic_launch_plan_from_env() -> InstallPlan | None:
    """Return the managed launch plan only when env/path/exe/auth all match."""
    value = os.environ.get(PLAN_ENV)
    if not value or not os.path.isabs(value):
        return None
    ready_value = os.environ.get(READY_ENV)
    if not ready_value or not os.path.isabs(ready_value):
        return None
    try:
        raw = Path(value)
        if any(part in (".", "..") for part in raw.parts):
            return None
        ready_raw = Path(ready_value)
        if any(part in (".", "..") for part in ready_raw.parts):
            return None
        candidate = Path(os.path.abspath(value))
        ready_candidate = Path(os.path.abspath(ready_value))
        ensure_safe_path(candidate)
        ensure_safe_path(ready_candidate)
        if ready_candidate.is_symlink():
            return None
        if ready_candidate.exists() and has_multiple_hard_links(ready_candidate):
            return None
        if (
            candidate.is_symlink()
            or not candidate.is_file()
            or has_multiple_hard_links(candidate)
        ):
            return None
        state_dir = candidate.parent
        state_root = state_dir.parent
        install_root = state_root.parent
        if (
            candidate.name != "install-plan.json"
            or state_root.name != "install-state"
            or _safe_plan_id(state_dir.name) is None
        ):
            return None
        if not getattr(sys, "frozen", False):
            return None
        exe = update_paths.raw_path(sys.executable)
        ensure_safe_path(exe)
        app_dir = exe.parent
        if (
            exe.name != "KindergartenManager.exe"
            or app_dir.name != "app"
            or not update_paths.same_path(app_dir, install_root / "app")
            or not update_paths.same_path(
                exe, install_root / "app" / "KindergartenManager.exe"
            )
            or not update_paths.is_safe_existing(exe)
        ):
            return None
        managed_root = update_paths.resolve_install_root(app_dir)
        if managed_root is None or not _same_path(managed_root, install_root):
            return None
        ensure_safe_path(state_dir)
        if state_dir.is_symlink() or not state_dir.is_dir():
            return None
        plan = load_plan(candidate)
        if (
            not _same_path(Path(plan.state_dir), state_dir)
            or not _same_path(plan.plan_path, candidate)
            or plan.plan_id != state_dir.name
            or not _same_path(Path(plan.install_root), install_root)
            or not _same_path(Path(plan.install_app_dir), app_dir)
            or not _same_path(Path(plan.new_app_path), exe)
            or not _same_path(plan.ready_path, ready_candidate)
            or not _same_path(plan.ready_path, state_dir / "ready.json")
            or os.path.lexists(plan.result_path)
        ):
            return None
        target = plan.target
        if not isinstance(target, dict):
            return None
        expected_fields = (
            "app_id",
            "channel",
            "version",
            "build_id",
            "package_format",
            "platform",
            "arch",
            "database_revision",
        )
        if not all(
            isinstance(target.get(key), str) and target.get(key)
            for key in expected_fields
        ):
            return None
        from update_identity import load_app_identity

        actual = load_app_identity(
            database_revision=target["database_revision"],
            path=app_dir / "_internal" / "build_identity.json",
            require_packaged=True,
        )
        if actual is None:
            return None
        for key, value in (
            ("app_id", actual.app_id),
            ("channel", actual.channel),
            ("version", actual.version),
            ("build_id", actual.build_id),
            ("package_format", actual.package_format),
            ("platform", actual.platform),
            ("arch", actual.arch),
            ("database_revision", actual.database_revision),
        ):
            if target.get(key) != value:
                return None
        auth_path = plan.auth_path
        ensure_safe_path(auth_path)
        if (
            auth_path.is_symlink()
            or not auth_path.is_file()
            or has_multiple_hard_links(auth_path)
        ):
            return None
        auth = read_authorization(plan)
        if auth.get("state") != "authorized":
            return None
        return plan
    except Exception:  # noqa: BLE001 - diagnostics never affect startup
        return None


def record_startup_stage_from_env(stage: str) -> None:
    """Best-effort bounded startup stage; inert for ordinary/untrusted runs."""
    if stage not in STARTUP_STAGES:
        return
    try:
        plan = _diagnostic_launch_plan_from_env()
        if plan is None:
            return
        state = Path(plan.state_dir)
        path = state / STARTUP_STAGE_FILE_NAME
        ensure_safe_path(path)
        if path.exists() and (
            path.is_symlink() or has_multiple_hard_links(path)
        ):
            return
        _atomic_json(path, {"schema_version": 1, "stage": stage})
    except Exception:  # noqa: BLE001 - diagnostics never affect startup
        return


def read_startup_stage(plan: InstallPlan) -> str | None:
    """Read only a valid bounded enum from this plan's startup-stage file."""
    try:
        path = Path(plan.state_dir) / STARTUP_STAGE_FILE_NAME
        ensure_safe_path(path)
        if (
            path.is_symlink()
            or not path.is_file()
            or has_multiple_hard_links(path)
            or path.stat().st_size > 1024
        ):
            return None
        data = strict_json_loads(path.read_bytes(), package=True)
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("schema_version"), int)
            or isinstance(data.get("schema_version"), bool)
            or data.get("schema_version") != 1
            or not set(data) <= {"schema_version", "stage", "updated_at"}
        ):
            return None
        if "updated_at" in data and _bounded_record_time(data.get("updated_at")) is None:
            return None
        stage = data.get("stage")
        if not isinstance(stage, str) or stage not in STARTUP_STAGES:
            return None
        return stage
    except Exception:  # noqa: BLE001 - unreadable diagnostics stay unknown
        return None


class ReadyReceiptWriter:
    """Write the new process's page-ready receipt for the updater.

    The page only echoes opaque plan identifiers from bootstrap; the actual
    process identity and runtime state are recorded by the host.
    """

    def __init__(
        self,
        plan: InstallPlan,
        *,
        identity: AppIdentity,
        runtime,
        service,
        service_port: int,
        ready_path: str | Path | None = None,
        verification_context: bool = False,
    ):
        self.plan = plan
        self.identity = identity
        self.runtime = runtime
        self.service = service
        self.service_port = int(service_port)
        self.verification_context = verification_context
        self.ready_path = (
            Path(ready_path)
            if ready_path is not None
            else Path(os.environ.get(READY_ENV, plan.ready_path))
        )
        self._lock = threading.Lock()
        self._written = False

    def public_bootstrap(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan.plan_id,
            "nonce": self.plan.nonce,
            "version": self.plan.target["version"],
            "build_id": self.plan.target["build_id"],
        }

    def confirm(
        self,
        payload: object,
        *,
        page_ready: bool = False,
    ) -> dict[str, Any]:
        if page_ready is not True:
            return {"accepted": False, "code": "READY_PAGE_NOT_CONFIRMED"}
        if not isinstance(payload, dict):
            return {"accepted": False, "code": "READY_PAYLOAD_INVALID"}
        for key in ("plan_id", "nonce", "version", "build_id"):
            if payload.get(key) != self.public_bootstrap()[key]:
                return {"accepted": False, "code": "READY_IDENTITY_MISMATCH"}
        expected = self.plan.target
        if (
            self.identity.app_id != expected["app_id"]
            or self.identity.channel != expected["channel"]
            or self.identity.version != expected["version"]
            or self.identity.build_id != expected["build_id"]
            or self.identity.package_format != expected["package_format"]
            or self.identity.database_revision != expected["database_revision"]
        ):
            return {"accepted": False, "code": "READY_TARGET_IDENTITY_MISMATCH"}
        if not getattr(self.runtime, "prepared", False):
            return {"accepted": False, "code": "READY_RUNTIME_NOT_READY"}
        revision = getattr(self.runtime, "current_revision", None)
        if revision != expected["database_revision"]:
            return {"accepted": False, "code": "READY_MIGRATION_MISMATCH"}
        try:
            data_dir = Path(self.runtime.data_dir).resolve()
            credential_root = Path(self.runtime.credential_root).resolve()
        except Exception:
            return {"accepted": False, "code": "READY_PATHS_UNKNOWN"}
        if data_dir != Path(self.plan.data_dir).resolve():
            return {"accepted": False, "code": "READY_DATA_ROOT_MISMATCH"}
        if credential_root != Path(self.plan.credential_root).resolve():
            return {"accepted": False, "code": "READY_CREDENTIAL_ROOT_MISMATCH"}
        try:
            service_alive = bool(self.service.alive())
        except Exception:
            service_alive = False
        if not service_alive:
            return {"accepted": False, "code": "READY_SERVICE_NOT_READY"}
        try:
            process = current_process_identity()
        except Exception:
            return {"accepted": False, "code": "READY_PROCESS_UNKNOWN"}
        expected_exe = Path(self.plan.new_app_path).resolve()
        if not self.verification_context:
            if Path(process.executable).resolve() != expected_exe:
                return {"accepted": False, "code": "READY_PROCESS_TARGET_MISMATCH"}
        with self._lock:
            if self._written:
                return {"accepted": False, "code": "READY_ALREADY_WRITTEN"}
            value = {
                "schema_version": RECEIPT_SCHEMA,
                "plan_id": self.plan.plan_id,
                "nonce": self.plan.nonce,
                "version": self.identity.version,
                "build_id": self.identity.build_id,
                "app_id": self.identity.app_id,
                "package_format": self.identity.package_format,
                "database_revision": revision,
                "data_dir": str(data_dir),
                "credential_root": str(credential_root),
                "identity": self.identity.as_dict(),
                "pid": process.pid,
                "creation_time": process.creation_time,
                "executable": process.executable,
                "runtime_ready": True,
                "service_ready": True,
                "page_ready": True,
                "service_port": self.service_port,
                "written_at": _now(),
            }
            try:
                _atomic_json(self.ready_path, value)
            except OSError:
                return {"accepted": False, "code": "READY_WRITE_FAILED"}
            record_startup_stage_from_env("ready_confirmed")
            self._written = True
        return {"accepted": True, "plan_id": self.plan.plan_id}


class InstallCoordinator:
    """Old-host side of U2: one plan bound to one close request."""

    def __init__(
        self,
        *,
        identity: AppIdentity,
        data_dir: str | Path,
        credential_root: str | Path,
        install_root: str | Path | None = None,
        app_dir: str | Path | None = None,
        helper_command: list[str] | None = None,
        release_config: str | Path | None = None,
        test_only: bool = False,
        new_app_command: list[str] | None = None,
        helper_version: str | None = None,
    ):
        self.identity = identity
        self.data_dir = Path(data_dir)
        self.credential_root = Path(credential_root)
        self.install_root = (
            Path(install_root) if install_root is not None else update_paths.install_root()
        )
        self.app_dir = (
            Path(app_dir) if app_dir is not None else update_paths.install_app_dir()
        )
        self.helper_command = list(helper_command or [])
        self.release_config = release_config
        self.test_only = test_only
        self.new_app_command = list(new_app_command or [])
        if helper_version is not None:
            self._helper_version = helper_version
        elif self.test_only:
            self._helper_version = None
        else:
            helper_path = (
                Path(self.helper_command[0])
                if self.helper_command
                else self.install_root / "updater" / DEFAULT_HELPER_NAME
            )
            self._helper_version = _read_helper_version(helper_path)
        capabilities = helper_preview_capabilities(self._helper_version)
        self._helper_preview_capabilities = (
            list(capabilities) if capabilities is not None else None
        )
        self._lock = threading.RLock()
        self._plan: InstallPlan | None = None
        self._awaiting_close = False
        self._arm_deadline = 0.0
        self._helper: subprocess.Popen | None = None
        self._state = "idle"
        self._reason: str | None = None
        self._destroyer = None
        self._recovery_checked = False
        self._recovery_reason: str | None = None
        self._last_install_failure: dict[str, Any] | None = None
        self._unresolved_install: dict[str, Any] | None = None
        self._page_business_ready = False
        self._recovery_check()

    def set_page_business_ready(self, ready: bool = True) -> None:
        """Record a host-verified ``page_business_ready`` for this process.

        Only the host bridge calls this after its ticket/readiness checks.
        A fresh bootstrap or a retired host clears it again.
        """
        with self._lock:
            self._page_business_ready = ready is True

    def set_destroyer(self, destroyer) -> None:
        with self._lock:
            self._destroyer = destroyer

    # -- persistent recovery ---------------------------------------------
    def _recovery_check(self) -> None:
        with self._lock:
            # While this coordinator owns no plan it is an observer of the
            # persistent install state.  Re-scan on every state/prepare call:
            # a helper that was alive when first seen may later have completed
            # successfully, and the same coordinator must recover without a
            # restart.  An active own plan is guarded by the in-memory busy
            # state instead of being reclassified from its own incomplete
            # files.
            if self._plan is None:
                self._recovery_checked = True
                self._recovery_reason = self._scan_persistent_state()
                return
            if self._recovery_checked:
                return
            self._recovery_checked = True
            self._recovery_reason = self._scan_persistent_state()

    @staticmethod
    def _valid_success_receipt(plan: InstallPlan, result: dict[str, Any]) -> bool:
        return valid_success_receipt(plan, result)

    def _actual_installed_identity(self) -> dict[str, str] | None:
        """Read the canonical app's on-disk identity and match the running one."""
        identity_path = self.app_dir / "_internal" / "build_identity.json"
        try:
            ensure_safe_path(self.app_dir)
            ensure_safe_path(identity_path)
            if identity_path.is_symlink() or not identity_path.is_file():
                return None
            if has_multiple_hard_links(identity_path):
                return None
            raw = strict_json_loads(identity_path.read_bytes(), package=True)
        except (OSError, PathSafetyError, ManifestError):
            return None
        if (
            not isinstance(raw, dict)
            or set(raw) != set(_ACTUAL_IDENTITY_FIELDS)
            or not all(
                isinstance(raw.get(key), str) and raw.get(key)
                for key in _ACTUAL_IDENTITY_FIELDS
            )
        ):
            return None
        expected = self.identity.as_dict()
        if any(raw.get(key) != expected.get(key) for key in _ACTUAL_IDENTITY_FIELDS):
            return None
        return {key: raw[key] for key in _ACTUAL_IDENTITY_FIELDS}

    @staticmethod
    def _unresolved_summary(
        plan: InstallPlan, result: dict[str, Any], unknown_time: datetime
    ) -> dict[str, Any] | None:
        target = plan.target
        version = target.get("version") if isinstance(target, dict) else None
        if (
            not isinstance(version, str)
            or len(version) > 80
            or _safety_version_key(version) is None
        ):
            return None
        code = _safe_failure_code(result.get("code")) or "INSTALL_RESULT_UNKNOWN"
        utc = unknown_time.astimezone(timezone.utc)
        updated_at = utc.strftime("%Y-%m-%dT%H:%M:%S")
        if utc.microsecond:
            updated_at += f".{utc.microsecond:06d}"
        updated_at += "Z"
        return {
            "target_version": version,
            "code": code,
            "updated_at": updated_at,
        }

    def _scan_persistent_state(self) -> str | None:
        self._last_install_failure = None
        self._unresolved_install = None
        root = self.install_root / "install-state"
        if not root.is_dir():
            return None
        reason: str | None = None
        successes: list[tuple[datetime, tuple[Any, ...], Path]] = []
        unknowns: list[dict[str, Any]] = []
        failures: list[tuple[datetime, dict[str, Any]]] = []

        def note(value: str) -> None:
            nonlocal reason
            if reason is None:
                reason = value

        for state in sorted(root.iterdir()):
            if not state.is_dir():
                continue
            try:
                plan = load_plan(state / "install-plan.json")
            except InstallPlanError:
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            if _safe_plan_id(plan.plan_id) is None:
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            if state.name != plan.plan_id:
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            if not _same_path(Path(plan.state_dir), state):
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            if not _same_path(plan.plan_path, state / "install-plan.json"):
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            if not _same_path(Path(plan.install_root), self.install_root):
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            if not isinstance(plan.target, dict):
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            result_path = state / "install-result.json"
            result: dict[str, Any] | None = None
            if result_path.is_file():
                try:
                    result = _safe_json(result_path)
                except InstallPlanError:
                    note("INSTALL_RECOVERY_RECORD_INVALID")
                    continue
                if (
                    result.get("schema_version") != RESULT_SCHEMA
                    or result.get("plan_id") != plan.plan_id
                    or result.get("nonce") != plan.nonce
                ):
                    note("INSTALL_RECOVERY_RECORD_INVALID")
                    continue
            helper_path = state / "helper-process.json"
            if helper_path.is_file():
                try:
                    helper_raw = _safe_json(helper_path)
                    helper = identity_from_dict(helper_raw)
                except InstallPlanError:
                    note("INSTALL_RECOVERY_RECORD_INVALID")
                    continue
                if helper is None:
                    note("INSTALL_RECOVERY_RECORD_INVALID")
                    continue
                if process_matches(helper):
                    note("INSTALL_HELPER_ALIVE")
                    continue
            if result is not None and result.get("status") == "success":
                if not self._valid_success_receipt(plan, result):
                    note("INSTALL_RECOVERY_RECEIPT_INVALID")
                    continue
                success_time = _bounded_record_time(result.get("updated_at"))
                target_key = _safety_version_key(plan.target.get("version"))
                if success_time is None or target_key is None:
                    note("INSTALL_RECOVERY_RECORD_INVALID")
                    continue
                successes.append(
                    (success_time, target_key, Path(plan.install_app_dir))
                )
                continue
            try:
                phases = read_phases_at(state / "phases")
            except InstallPlanError:
                note("INSTALL_PHASE_RECORD_INVALID")
                continue
            if result is None:
                note("INSTALL_RESULT_MISSING")
                continue
            status = result.get("status")
            if status == "unknown":
                unknown_time = _bounded_record_time(result.get("updated_at"))
                target_key = _safety_version_key(plan.target.get("version"))
                if unknown_time is None or target_key is None:
                    note("INSTALL_RECOVERY_RECORD_INVALID")
                else:
                    if self._late_timeout_receipt_covers(
                        plan, result, unknown_time
                    ):
                        continue
                    unknowns.append(
                        {
                            "time": unknown_time,
                            "key": target_key,
                            "app": Path(plan.install_app_dir),
                            "channel": plan.target.get("channel"),
                            "plan": plan,
                            "result": result,
                        }
                    )
                continue
            if status not in ("failed", "revoked"):
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            unsafe = {
                "old_app_backed_up",
                "new_app_moved",
                "new_process_started",
            }
            phase_names = {item.get("phase") for item in phases}
            switched = {"new_app_moved", "new_process_started"} & phase_names
            # A failed directory switch that restored the unchanged old
            # tree is a definite pre-launch failure, not an ambiguous
            # half-install.  Only a later move/start or a missing restore
            # record keeps the plan in needs_review.
            if "old_app_restored" in phase_names and not switched:
                definite = True
            elif phase_names & unsafe:
                note("INSTALL_RESULT_NEEDS_REVIEW")
                continue
            else:
                # A definite pre-switch failure/revocation is terminal and
                # does not block a later, separate install.
                definite = True
            if status == "revoked":
                # Revocation is not an install failure and must never be
                # echoed as one.
                continue
            assert definite
            candidate = _failure_summary(plan, result)
            if candidate is None:
                note("INSTALL_RECOVERY_RECORD_INVALID")
                continue
            failures.append(candidate)
        if reason is not None:
            return reason
        for unknown in sorted(
            unknowns,
            key=lambda item: (item["time"], item["plan"].plan_id),
        ):
            unknown_time = unknown["time"]
            if self._stale_unknown_covered(
                unknown_time,
                unknown["key"],
                unknown["app"],
                successes,
            ):
                continue
            if self._install_completion_covers(
                unknown_time,
                unknown["key"],
                unknown["app"],
                unknown["channel"],
                plan=unknown["plan"],
            ):
                continue
            self._unresolved_install = self._unresolved_summary(
                unknown["plan"], unknown["result"], unknown["time"]
            )
            # The first still-uncovered historical unknown blocks; keep the
            # genuine uncertainty and expose only that bounded summary.
            return "INSTALL_RESULT_UNKNOWN"
        if failures:
            current_key = _safety_version_key(self.identity.version)
            eligible: list[
                tuple[datetime, tuple[Any, ...], dict[str, Any]]
            ] = []
            for failure_time, summary in failures:
                target_key = _safety_version_key(summary["target_version"])
                if target_key is None:
                    return "INSTALL_RECOVERY_RECORD_INVALID"
                if current_key is not None and current_key >= target_key:
                    # The currently installed identity already reached the
                    # failed target; no new success record is needed.
                    continue
                suppressed = any(
                    success_key >= target_key and success_time > failure_time
                    for success_time, success_key, _success_app in successes
                )
                if not suppressed:
                    eligible.append((failure_time, target_key, summary))
            if eligible:
                self._last_install_failure = max(
                    eligible, key=lambda item: (item[0], item[1])
                )[2]
        return None

    def _stale_unknown_covered(
        self,
        unknown_time: datetime,
        unknown_key: tuple[Any, ...],
        unknown_app: Path,
        successes: list[tuple[datetime, tuple[Any, ...], Path]],
    ) -> bool:
        """Whether a later successful install fully replaced this unknown plan.

        The proof is deliberately narrow: the running identity must already be
        at least the unknown target, the unknown must belong to exactly this
        program directory, and a later valid success receipt for the same
        directory must reach at least the same target. A success in a different
        directory, an earlier/equal-time record, a lower target, or a running
        identity behind the success all keep the unknown blocked.
        """
        current_key = _safety_version_key(self.identity.version)
        if current_key is None or current_key < unknown_key:
            return False
        if not _same_path(unknown_app, self.app_dir):
            return False
        for success_time, success_key, success_app in successes:
            if success_time <= unknown_time:
                continue
            if success_key < unknown_key:
                continue
            if current_key < success_key:
                continue
            if not _same_path(success_app, self.app_dir):
                continue
            if not _same_path(success_app, unknown_app):
                continue
            return True
        return False

    def _install_completion_covers(
        self,
        unknown_time: datetime,
        unknown_key: tuple[Any, ...],
        unknown_app: Path,
        unknown_channel: object,
        *,
        plan: InstallPlan | None = None,
    ) -> bool:
        """Whether a later completed full Inno install replaced the app tree.

        This is independent evidence from the HKCU uninstall key written at
        ssDone.  It is usable only after this host's real page_business_ready
        was accepted with its current ticket; the running canonical process,
        its creation time (not earlier than completion), original data and
        credential roots, identity, directory and channel must all match.
        History is never edited and a future/unbounded time is refused.
        """
        if not self._page_business_ready:
            return False
        if unknown_channel not in ("stable", "preview"):
            return False
        if self.identity.channel != unknown_channel:
            return False
        current_key = _safety_version_key(self.identity.version)
        if current_key is None or current_key < unknown_key:
            return False
        canonical_app = Path(self.install_root) / "app"
        if not _same_path(self.app_dir, canonical_app):
            return False
        if not _same_path(unknown_app, canonical_app):
            return False
        if plan is None:
            return False
        target = plan.target
        if not isinstance(target, dict) or target.get("app_id") != self.identity.app_id:
            return False
        if not _same_path(Path(plan.install_app_dir), canonical_app):
            return False
        if not _same_path(Path(plan.new_app_path), canonical_app / "KindergartenManager.exe"):
            return False
        try:
            if Path(plan.data_dir).resolve() != Path(self.data_dir).resolve():
                return False
            if Path(plan.credential_root).resolve() != Path(
                self.credential_root
            ).resolve():
                return False
        except (OSError, TypeError):
            return False
        if self._actual_installed_identity() is None:
            return False
        try:
            running = current_process_identity()
        except Exception:  # noqa: BLE001 - unverifiable process is refused
            return False
        canonical_exe = os.path.normcase(
            os.path.abspath(str(canonical_app / "KindergartenManager.exe"))
        )
        if (
            not running.executable
            or os.path.normcase(os.path.abspath(running.executable))
            != canonical_exe
        ):
            return False
        if (
            not isinstance(running.creation_time, int)
            or isinstance(running.creation_time, bool)
            or running.creation_time <= 0
        ):
            return False
        try:
            proof = update_paths.read_install_completion_proof(
                self.identity.channel
            )
        except Exception:  # noqa: BLE001 - unreadable proof is not evidence
            return False
        if not isinstance(proof, dict):
            return False
        if proof.get("channel") != self.identity.channel:
            return False
        if proof.get("version") != self.identity.version:
            return False
        if proof.get("build_id") != self.identity.build_id:
            return False
        if proof.get("display_version") != self.identity.version:
            return False
        location = proof.get("install_location")
        if not isinstance(location, str):
            return False
        location = location.strip().strip('"')
        if not location:
            return False
        try:
            if not Path(location).is_absolute():
                return False
            if not update_paths.same_path(location, self.install_root):
                return False
            if not update_paths.is_safe_existing(location):
                return False
            if not update_paths.is_safe_existing(self.app_dir):
                return False
        except Exception:  # noqa: BLE001 - path safety is mandatory
            return False
        comments = proof.get("comments")
        if not isinstance(comments, str):
            return False
        if not self.identity.build_id or (
            self.identity.build_id.casefold() not in comments.casefold()
        ):
            return False
        filetime = proof.get("completed_filetime")
        if (
            not isinstance(filetime, int)
            or isinstance(filetime, bool)
            or filetime <= 0
        ):
            return False
        try:
            completed = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(
                microseconds=filetime // 10
            )
        except (OverflowError, ValueError):
            return False
        if not (_RECORD_MIN_YEAR <= completed.year <= _RECORD_MAX_YEAR):
            return False
        if completed <= unknown_time:
            return False
        if completed > datetime.now(timezone.utc):
            return False
        if running.creation_time < filetime:
            return False
        return True

    def _late_timeout_receipt_covers(
        self,
        plan: InstallPlan,
        result: dict[str, Any],
        unknown_time: datetime,
    ) -> bool:
        """Re-verify a late ready receipt for the same running new process.

        Only a genuine ``INSTALL_READY_TIMEOUT`` unknown may use this narrow
        path.  The current process must be the exact same PID/creation time
        that wrote the complete ready receipt into this plan's state dir.
        """
        if result.get("status") != "unknown":
            return False
        if result.get("code") != "INSTALL_READY_TIMEOUT":
            return False
        target = plan.target
        if not isinstance(target, dict):
            return False
        for key, value in (
            ("app_id", self.identity.app_id),
            ("channel", self.identity.channel),
            ("version", self.identity.version),
            ("build_id", self.identity.build_id),
            ("package_format", self.identity.package_format),
            ("database_revision", self.identity.database_revision),
        ):
            if target.get(key) != value:
                return False
        canonical_app = Path(self.install_root) / "app"
        if not _same_path(self.app_dir, canonical_app):
            return False
        if not _same_path(plan.install_app_dir, canonical_app):
            return False
        if self._actual_installed_identity() is None:
            return False
        result_pid = result.get("pid")
        if (
            not isinstance(result_pid, int)
            or isinstance(result_pid, bool)
            or result_pid <= 0
        ):
            return False
        ready_path = Path(plan.ready_path)
        try:
            ensure_safe_path(ready_path)
            if ready_path.is_symlink() or not ready_path.is_file():
                return False
            if has_multiple_hard_links(ready_path):
                return False
            receipt = strict_json_loads(ready_path.read_bytes(), package=True)
        except (OSError, PathSafetyError, ManifestError):
            return False
        if not isinstance(receipt, dict):
            return False
        checks = (
            ("schema_version", RECEIPT_SCHEMA),
            ("plan_id", plan.plan_id),
            ("nonce", plan.nonce),
            ("version", target.get("version")),
            ("build_id", target.get("build_id")),
            ("app_id", target.get("app_id")),
            ("package_format", target.get("package_format")),
            ("database_revision", target.get("database_revision")),
        )
        if any(receipt.get(key) != value for key, value in checks):
            return False
        if (
            receipt.get("runtime_ready") is not True
            or receipt.get("service_ready") is not True
            or receipt.get("page_ready") is not True
        ):
            return False
        try:
            plan_data = Path(plan.data_dir).resolve()
            current_data = Path(self.data_dir).resolve()
            receipt_data = Path(str(receipt.get("data_dir"))).resolve()
            plan_credential = Path(plan.credential_root).resolve()
            current_credential = Path(self.credential_root).resolve()
            receipt_credential = Path(
                str(receipt.get("credential_root"))
            ).resolve()
            if not (
                plan_data == current_data == receipt_data
                and plan_credential == current_credential == receipt_credential
            ):
                return False
        except (OSError, TypeError):
            return False
        receipt_pid = receipt.get("pid")
        receipt_created = receipt.get("creation_time")
        if (
            not isinstance(receipt_pid, int)
            or isinstance(receipt_pid, bool)
            or receipt_pid <= 0
            or receipt_pid != result_pid
            or not isinstance(receipt_created, int)
            or isinstance(receipt_created, bool)
            or receipt_created <= 0
        ):
            return False
        try:
            current = current_process_identity()
        except Exception:  # noqa: BLE001 - unverifiable process is refused
            return False
        if current.pid != receipt_pid or current.creation_time != receipt_created:
            return False
        canonical_exe = os.path.normcase(
            os.path.abspath(str(canonical_app / "KindergartenManager.exe"))
        )
        expected_exe = os.path.normcase(
            os.path.abspath(str(plan.new_app_path))
        )
        if expected_exe != canonical_exe:
            return False
        receipt_exe = receipt.get("executable")
        if not isinstance(receipt_exe, str) or not receipt_exe:
            return False
        if os.path.normcase(os.path.abspath(receipt_exe)) != canonical_exe:
            return False
        if not current.executable or os.path.normcase(
            os.path.abspath(current.executable)
        ) != canonical_exe:
            return False
        written = _bounded_record_time(receipt.get("written_at"))
        if written is None or written < unknown_time:
            return False
        if written > datetime.now(timezone.utc):
            return False
        try:
            phases = read_phases_at(Path(plan.state_dir) / "phases")
        except InstallPlanError:
            return False
        phase_names: set[str] = set()
        timeout_phase = False
        started_pid_matched = False
        for item in phases:
            if not isinstance(item, dict):
                return False
            phase = item.get("phase")
            if not isinstance(phase, str):
                return False
            phase_names.add(phase)
            if phase in ("failed", "revoked"):
                return False
            if phase == "unknown":
                if item.get("code") != "INSTALL_READY_TIMEOUT":
                    return False
                timeout_phase = True
            if phase == "new_process_started":
                phase_pid = item.get("pid")
                if (
                    not isinstance(phase_pid, int)
                    or isinstance(phase_pid, bool)
                    or phase_pid <= 0
                    or phase_pid != result_pid
                ):
                    return False
                started_pid_matched = True
        if (
            not timeout_phase
            or "new_app_moved" not in phase_names
            or not started_pid_matched
        ):
            return False
        lock = Path(plan.install_root) / ".update-install.lock"
        try:
            if lock.exists() and not probe_file_not_occupied(lock):
                return False
        except Exception:  # noqa: BLE001 - busy/unknown lock stays blocked
            return False
        return True

    # -- public state -----------------------------------------------------
    def _busy_locked(self) -> bool:
        self._recovery_check()
        if self._recovery_reason is not None:
            return True
        if self._state in ("pending", "bound", "authorized", "unknown"):
            return True
        if self._helper is not None and self._helper.poll() is None:
            return True
        if self._plan is not None:
            result = read_result(self._plan)
            if result is not None and result.get("status") == "unknown":
                # An unknown result must be checked by the user/maintenance
                # path; never silently start a second plan over it.
                return True
        return False

    def install_available(self) -> bool:
        with self._lock:
            return not self._busy_locked()

    def state(self) -> dict[str, Any]:
        with self._lock:
            available = not self._busy_locked()
            result = read_result(self._plan) if self._plan is not None else None
            state = "needs_review" if self._recovery_reason else self._state
            failure = self._last_install_failure
            if failure is not None and self._plan is not None and self._state in (
                "pending",
                "bound",
                "authorized",
                "unknown",
            ):
                # A live handoff of a newer plan takes precedence over a
                # historical failure digest.
                failure = None
            return {
                "install_state": state,
                "install_plan_id": self._plan.plan_id if self._plan else None,
                "install_result": result,
                "install_reason": self._recovery_reason or self._reason,
                "unresolved_install": (
                    dict(self._unresolved_install)
                    if self._recovery_reason == "INSTALL_RESULT_UNKNOWN"
                    and self._unresolved_install is not None
                    else None
                ),
                "install_available": available,
                "helper_version": self._helper_version,
                "helper_preview_capabilities": self._helper_preview_capabilities,
                "last_install_failure": (
                    dict(failure) if failure is not None else None
                ),
            }

    # -- close lifecycle --------------------------------------------------
    def prepare_from_manager(self, manager) -> dict[str, Any]:
        with self._lock:
            if self._busy_locked():
                return {
                    "accepted": False,
                    "state": "needs_review" if self._recovery_reason else self._state,
                    "reason": self._recovery_reason or "INSTALL_BUSY",
                }
            try:
                payload = manager.install_payload()
            except Exception as exc:
                self._state = "failed"
                self._reason = getattr(exc, "code", "INSTALL_NOT_READY")
                return {
                    "accepted": False,
                    "state": self._state,
                    "reason": self._reason,
                }
            try:
                target_version = payload["manifest"].version
            except (KeyError, TypeError, AttributeError):
                target_version = None
            compatibility = (
                helper_target_error(self._helper_version, target_version)
                if isinstance(target_version, str)
                else None
            )
            if compatibility is not None:
                self._state = "failed"
                self._reason = compatibility
                return {
                    "accepted": False,
                    "state": self._state,
                    "reason": compatibility,
                    "message": (
                        "当前安装的独立更新器不能识别该目标的版本编号；"
                        "请退出程序后运行本次发布的完整安装程序"
                    ),
                }
            try:
                plan = build_install_plan(
                    identity=self.identity,
                    manifest=payload["manifest"],
                    metadata_raw=payload["metadata_raw"],
                    staging_dir=payload["staging_dir"],
                    package_zip=payload["package_zip"],
                    data_dir=self.data_dir,
                    credential_root=self.credential_root,
                    install_root=self.install_root,
                    app_dir=self.app_dir,
                    helper_command=self.helper_command or None,
                    release_config=self.release_config,
                    new_app_command=self.new_app_command,
                    test_only=self.test_only,
                )
            except InstallPlanError as exc:
                self._state = "failed"
                self._reason = exc.code
                return {
                    "accepted": False,
                    "state": self._state,
                    "reason": exc.code,
                    "message": exc.message,
                }
            self._plan = plan
            self._last_install_failure = None
            self._state = "pending"
            self._awaiting_close = True
            self._arm_deadline = time.monotonic() + ARM_GRACE_SECONDS
            try:
                self._start_helper()
            except Exception:
                self._state = "failed"
                self._reason = "INSTALL_HELPER_START_FAILED"
                write_result(plan, "failed", "INSTALL_HELPER_START_FAILED")
                return {
                    "accepted": False,
                    "state": self._state,
                    "reason": self._reason,
                }
            return {
                "accepted": True,
                "state": self._state,
                "plan_id": plan.plan_id,
                "target": {
                    "version": plan.target["version"],
                    "build_id": plan.target["build_id"],
                },
            }

    def _start_helper(self) -> None:
        assert self._plan is not None
        command = list(self.helper_command)
        if not command:
            command = [self._plan.helper_path]
        command.extend(["--plan", str(self._plan.plan_path)])
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        self._helper = subprocess.Popen(
            command,
            cwd=str(self._plan.state_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
        _append_phase(self._plan, "helper_started", pid=self._helper.pid)
        try:
            identity = process_identity(self._helper.pid)
            if identity is not None:
                write_helper_process(self._plan, identity)
        except Exception:
            pass

    def bind_close(self, request_id: str, generation: int | None) -> None:
        with self._lock:
            if self._plan is None:
                return
            if self._state == "bound":
                # A newer close cannot inherit an older install authorization.
                try:
                    auth = read_authorization(self._plan)
                except InstallPlanError:
                    auth = {}
                if auth.get("close_request_id") != request_id:
                    self._revoke_locked(request_id, "INSTALL_CLOSE_SUPERSEDED")
                return
            if self._state != "pending":
                return
            if not self._awaiting_close:
                return
            if time.monotonic() > self._arm_deadline:
                self._revoke_locked(None, "INSTALL_CLOSE_NOT_STARTED")
                return
            self._awaiting_close = False
            write_authorization(
                self._plan,
                state="pending",
                close_request_id=request_id,
                close_generation=generation,
            )
            self._state = "bound"
            _append_phase(
                self._plan,
                "close_bound",
                close_request_id=request_id,
                close_generation=generation,
            )

    def finalize_close(self, request_id: str, generation: int | None) -> None:
        with self._lock:
            if self._plan is None or self._state not in ("pending", "bound"):
                return
            auth = None
            try:
                auth = read_authorization(self._plan)
            except InstallPlanError:
                self._revoke_locked(request_id, "INSTALL_AUTH_INVALID")
                return
            if auth.get("close_request_id") != request_id:
                return
            write_authorization(
                self._plan,
                state="authorized",
                close_request_id=request_id,
                close_generation=generation,
            )
            self._state = "authorized"
            _append_phase(
                self._plan,
                "close_finalized",
                close_request_id=request_id,
                close_generation=generation,
            )

    def cancel_close(self, request_id: str | None, reason: str) -> None:
        with self._lock:
            if self._plan is None:
                return
            try:
                auth = read_authorization(self._plan)
            except InstallPlanError:
                auth = {}
            bound = auth.get("close_request_id")
            if request_id is not None and bound not in (None, request_id):
                return
            if self._state == "authorized" and request_id is None:
                return
            self._revoke_locked(request_id, reason)

    def _revoke_locked(self, request_id: str | None, reason: str) -> None:
        if self._plan is None:
            return
        write_authorization(
            self._plan,
            state="revoked",
            close_request_id=request_id,
            close_generation=None,
            reason=reason,
        )
        self._state = "revoked"
        self._reason = reason
        self._awaiting_close = False
        _append_phase(self._plan, "authorization_revoked", reason=reason)
        write_result(self._plan, "revoked", reason)

    def close_failed(self, request_id: str | None, reason: str) -> None:
        self.cancel_close(request_id, reason)

    def shutdown(self) -> None:
        with self._lock:
            if self._state in ("pending", "bound"):
                self._revoke_locked(None, "APP_SHUTDOWN")

    # -- window trigger ---------------------------------------------------
    def request_close(self) -> None:
        destroyer = self._destroyer
        if destroyer is None:
            return
        try:
            destroyer()
        except Exception:
            self.cancel_close(None, "INSTALL_DESTROY_FAILED")
