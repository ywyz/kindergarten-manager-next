"""Host-side maintenance coordinator for backup and restore.

This module owns only the host-facing operation registry and background
threads.  The backup engine and restore core are injected; the host never
touches SQL, barrier leases, prepared paths or package internals.  Opaque
target/selection ids are registered by the native-dialog layer, and every
start/confirm request is idempotent by caller request id.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

_LOGGER = logging.getLogger(__name__)


class MaintenanceHostError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _forget_ai_keys(root: Path, db_path: Path | None = None) -> int:
    """Remove *this profile's* DPAPI master keys, never the shared root.

    The AI credential store keeps one protected master key per
    ``<credential_root>/<database_uuid>/<key_id>.dpapi``.  A credential root can
    hold more than one profile (a restored or second archive), so a recursive
    delete would destroy another teacher's key.  Instead the key ids are read
    from this archive's own ``local_ai_credentials`` rows and each file is removed
    through :meth:`CredentialStore.clear_master_key`, which re-verifies the
    restricted DACL and refuses junctions/hardlinks.

    Returns 1 when every own key is gone (including "there were none").
    """
    if db_path is None or not Path(db_path).is_file():
        return 0
    try:
        import sqlite3

        connection = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "SELECT DISTINCT key_id FROM local_ai_credentials "
                "WHERE key_id IS NOT NULL"
            ).fetchall()
        finally:
            connection.close()
    except Exception:  # noqa: BLE001 - unreadable archive clears nothing
        return 0
    key_ids = [row[0] for row in rows if isinstance(row[0], str) and row[0]]
    if not key_ids:
        return 1
    try:
        from app.local.credentials import CredentialStore

        for key_id in key_ids:
            CredentialStore(root, _database_uuid_of(db_path)).clear_master_key(key_id)
        return 1
    except Exception:  # noqa: BLE001 - best effort, reported as its own count
        return 0


def _database_uuid_of(db_path: Path) -> str:
    """The archive's own database uuid (one per profile in ``local_ai_state``)."""
    import sqlite3

    connection = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT database_uuid FROM local_ai_state LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    if not row or not isinstance(row[0], str):
        raise RuntimeError("database_uuid missing")
    return row[0]


_DIAG_EVENT_FALLBACK = {
    "webdav_backup": "WEBDAV_BACKUP_FAILED",
    "webdav_download": "WEBDAV_DOWNLOAD_FAILED",
    "webdav_restore": "RESTORE_FAILED",
    "local_restore": "RESTORE_FAILED",
    "local_backup": "BACKUP_FAILED",
}

# Restore-phase codes mapped onto the shared finite vocabulary; anything
# unlisted keeps its own code only when the vocabulary already knows it
# (normalize_error_code decides) and otherwise merges to RESTORE_FAILED.
_RESTORE_DIAG_CODE = {
    "RESTORE_RESTART_REQUIRED": "RESTORE_RECOVERY_REQUIRED",
    "RESTORE_RECOVERY_REQUIRED": "RESTORE_RECOVERY_REQUIRED",
    "REOPEN_FAILED": "RESTORE_REOPEN_FAILED",
    "RESTORE_REOPEN_FAILED": "RESTORE_REOPEN_FAILED",
    "RESTORE_PACKAGE_INVALID": "RESTORE_PACKAGE_INVALID",
    "WRONG_PASSWORD": "RESTORE_PASSWORD_INVALID",
    "RESTORE_FAILED": "RESTORE_INSTALL_FAILED",
    "RESTORE_PROTECTION_FAILED": "RESTORE_PROTECTION_FAILED",
}


def _restore_diag_code(code: str) -> str:
    """Map one restore core code onto the finite diagnostics vocabulary."""
    value = str(code or "")
    return _RESTORE_DIAG_CODE.get(value, value)


def _diagnostics_record(
    event_type: str,
    result: str,
    error_code: str | None = None,
    *,
    weekly_diagnostic: dict | None = None,
) -> None:
    """Best-effort fixed-shape diagnostic event; never blocks maintenance.

    The bounded ring lives in ``app.local.diagnostics`` (same process as the
    local API server thread).  A failure to record is swallowed: the backup
    or restore result itself is authoritative.  A failure code merges into
    the shared finite vocabulary (the detailed core code stays in the
    operation status the teacher already sees); ok/cancel results keep no
    code at all.  Recorded codes are fixed identifiers only: never a URL,
    password, path or exception text.
    """
    if error_code is not None:
        fallback = _DIAG_EVENT_FALLBACK.get(event_type, "UNKNOWN_ERROR")
        if event_type in ("webdav_restore", "local_restore"):
            error_code = _restore_diag_code(error_code)
        try:
            from app.diagnostics_contract import normalize_error_code

            error_code = normalize_error_code(error_code, fallback)
        except Exception:  # noqa: BLE001 - diagnostics never hinder business
            error_code = fallback
    try:
        from app.local import diagnostics

        if (
            result == "failed"
            and event_type in ("local_backup", "webdav_backup")
            and weekly_diagnostic is not None
        ):
            diagnostics.record(
                event_type,
                result,
                error_code,
                weekly_diagnostic=weekly_diagnostic,
            )
        else:
            diagnostics.record(event_type, result, error_code)
    except Exception:  # noqa: BLE001 - diagnostics never hinder business
        pass


_TERMINAL = {"completed", "cancelled", "error", "recovery_required", "downloaded"}
_TOO_LATE = {"switching", "reopening"}
# One chain-depth budget shared by *creating* and *restoring* a series.
#
# The bound is the container format's own member limit, not a policy choice:
# a daily incremental for decades still stays far below it, so a teacher who
# enables "first full, then daily incremental" never has to create another
# full point just because time passed.  A full point stays a teacher action.
try:  # the backend package is on sys.path for every real desktop run
    from app.local.backup_format import MAX_MEMBERS as _FORMAT_MAX_MEMBERS
except Exception:  # noqa: BLE001 - a host without the backend still bounds
    _FORMAT_MAX_MEMBERS = 250_000
# Layers above the full baseline that one series may hold.  Creating refuses
# to add layer ``MAX_CHAIN_LAYERS + 1``; restoring resolves exactly this many,
# so any chain the product writes can be read back.
MAX_CHAIN_LAYERS = max(366, int(_FORMAT_MAX_MEMBERS))
# Handed-to-panel WebDAV selections kept for an immediate retry/verify.  A
# version change or retirement removes the rest; this bound only limits
# abandoned staging if the panel never reports back.
_MAX_HANDED_SELECTIONS = 2

# Controlled progress keys from the core are mapped to teacher-facing text.
# Raw stages remain in the host operation for phase reasoning; they are never
# exposed as internal keys through the panel DTO.
_STAGE_TEXT = {
    "barrier": "准备备份",
    "db": "备份数据库",
    "db_validate": "校验数据库快照（包含周计划历史）",
    "package": "生成备份文件",
    "resources": "复制资源",
    "encrypt": "加密备份",
    "decrypt": "解密备份",
    "verify": "校验数据",
    "commit": "完成备份",
    "prepare": "准备恢复文件",
    "install": "准备切换档案",
    "protection": "保留恢复前保护副本",
    "switch": "替换当前档案",
    "installed": "安装完成",
    "upload": "上传备份",
    "download": "下载备份",
}
_MESSAGE_TEXT = {
    "准备备份": "准备备份",
    "数据库快照完成": "数据库快照完成",
    "校验数据库快照（包含周计划历史）": "校验数据库快照（包含周计划历史）",
    "生成备份文件": "生成备份文件",
    "备份文件生成完成": "备份文件生成完成",
    "加密备份": "加密备份",
    "解密备份": "解密备份",
    "校验备份": "校验备份",
    "上传备份": "上传备份",
    "本地备份包准备就绪": "本地备份包准备就绪",
    "备份完成": "备份完成",
    "复制数据库": "复制数据库",
    "复制受管资源": "复制受管资源",
    "校验完成": "校验完成",
    "copy_database": "复制数据库",
    "copy_resources": "复制资源",
    "intent": "准备恢复",
    "protection": "保留保护副本",
    "switch": "替换当前档案",
    "verify": "校验数据",
    "installed": "安装完成",
    "prepare": "准备恢复文件",
}


def _has_cjk(value: str) -> bool:
    return any("一" <= char <= "鿿" for char in value)


def _stage_text(raw: str) -> str:
    if raw in _STAGE_TEXT:
        return _STAGE_TEXT[raw]
    if raw and _has_cjk(raw):
        return raw
    return "维护操作进行中"


def _message_text(raw: str | None) -> str | None:
    if not raw:
        return None
    if raw in _MESSAGE_TEXT:
        return _MESSAGE_TEXT[raw]
    if _has_cjk(raw):
        return raw
    return "正在处理"


_WEEKLY_DIAGNOSTIC_TASK_LABELS = {
    "weekly_environment_setup": "环境创设",
    "weekly_materials_generate": "材料生成",
}


def _weekly_diagnostic_from_exception(exc: Any, code: str) -> dict | None:
    if code != "BACKUP_DB_LOGICAL_INVALID":
        return None
    try:
        from app.local.diagnostics import normalize_weekly_diagnostic

        value = getattr(exc, "weekly_diagnostic", None)
        if value is None:
            cause = getattr(exc, "__cause__", None)
            if cause is not None:
                value = getattr(cause, "weekly_diagnostic", None)
        return normalize_weekly_diagnostic(value)
    except Exception:  # noqa: BLE001 - diagnostics never hinders business
        return None


def _backup_db_validation_message(
    weekly_diagnostic: dict | None, *, remote_name: str | None = None
) -> str:
    message = "数据库快照校验失败。当前档案未更改"
    if isinstance(weekly_diagnostic, dict):
        task_type = weekly_diagnostic.get("task_type")
        draft_version = weekly_diagnostic.get("draft_version")
        label = (
            _WEEKLY_DIAGNOSTIC_TASK_LABELS.get(task_type)
            if type(task_type) is str
            else None
        )
        if label is not None and type(draft_version) is int:
            message = (
                "数据库快照校验失败，"
                f"周计划第 {draft_version} 版草稿的{label}任务"
                "与所选游戏记录不一致。当前档案未更改"
            )
    if remote_name is not None:
        return f"{message}，本次未上传到 {remote_name}。"
    return f"{message}。"


def _public(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    if isinstance(value, dict):
        return dict(value)
    return value


def _backup_mode(value: object) -> str:
    """New points are always full; incremental creation is retired.

    Teacher decision 2026-12-13: manual, scheduled and direct host calls all
    create full packages.  Older incremental packages remain restorable and
    are never deleted or rewritten.
    """
    return "full"


def _backup_created(
    result: Any, target: Path, *, kind: str = "full"
) -> dict[str, str]:
    """Display-only completion facts for one published package."""
    label = "增量备份" if kind == "incremental" else "备份文件"
    return {
        "display": f"{label}：{target.name}",
        "name": target.name,
        "kind": kind,
    }


class _MaintenanceHooks:
    """Wrap the host hooks so the host can mark the irreversible boundary.

    ``stop_transport`` returning True means the old server is confirmed dead
    and the core is about to close the engine and switch live files.  From
    that point a cancel is too late: accepting it and showing "已取消" would
    lie while the switch continues.
    """

    def __init__(self, host, base):
        self.host = host
        self.base = base

    def wait_host_idle(self, cancel) -> bool:
        if self.base is None:
            return True
        return bool(self.base.wait_host_idle(cancel))

    def stop_transport(self) -> bool:
        if self.base is None:
            return True
        confirmed = bool(self.base.stop_transport())
        if confirmed:
            self.host._transport_stopped = True
            self.host._mark_switching()
        return confirmed


class MaintenanceHost:
    def __init__(
        self,
        *,
        backup_service: Any = None,
        restore_core: Any = None,
        hooks: Any = None,
        app_version: str = "",
        source_identity: dict[str, Any] | None = None,
        reopen_host: Callable[[], dict[str, Any] | None] | None = None,
        before_reopen: Callable[[], None] | None = None,
        weekly_export_manager: Any = None,
        webdav_store: Any = None,
        webdav_client_factory: Callable[[Any], Any] | None = None,
        webdav_work_root: Path | None = None,
        schedule_store: Any = None,
        schedule_secret_store: Any = None,
        incremental_module: Any = None,
        nextcloud_store: Any = None,
    ):
        self.backup_service = backup_service
        self.restore_core = restore_core
        self._base_hooks = hooks
        self.weekly_export_manager = weekly_export_manager
        # Optional WebDAV endpoint store/client.  Both stay None when the
        # runtime has no credential root, and every WebDAV request then fails
        # with a readable "not available" error instead of a half-feature.
        self.webdav_store = webdav_store
        self.webdav_client_factory = webdav_client_factory
        self.webdav_work_root = Path(webdav_work_root) if webdav_work_root else None
        # Automatic/incremental backup wiring.  All three are optional: a
        # runtime without a credential root simply has no schedule store and
        # every schedule request answers "not available" instead of
        # half-working.  The incremental container module is injected so the
        # host never imports it at module import time.
        self.schedule_store = schedule_store
        self.schedule_secret_store = schedule_secret_store
        self.incremental_module = incremental_module
        # Independent Nextcloud target: its own endpoint + credentials under the
        # same WebDAV transport/protection, so it never shares the generic
        # target's store.  Optional; absent keeps the Nextcloud entry closed.
        self.nextcloud_store = nextcloud_store
        self._managed_selections: dict[str, Any] = {}
        self._managed_consumed: set[str] = set()
        # Read-only remote origin of a WebDAV-staged selection.  Kept apart
        # from ``_managed_selections`` (which is about staging lifetime) so a
        # verify never has to rediscover the endpoint that produced the file.
        self._remote_selections: dict[str, dict[str, Any]] = {}
        self.hooks = _MaintenanceHooks(self, hooks)
        self.app_version = app_version
        self.source_identity = dict(source_identity or {})
        # Host-owned continuation after the core reopened the engine: create
        # the new app/token/scope/executor/service/window and wait for the new
        # page to load business.  The core never performs this work.
        self.reopen_host = reopen_host
        # Host-owned retirement that must run BEFORE core.reopen() exposes the
        # new engine to a new window.  It must not block this operation's own
        # read-only status query.
        self.before_reopen = before_reopen
        self._transport_stopped = False
        # Display-only completion text for the new page after a successful
        # restore.  It contains the protection location and retention wording
        # only; it is never a path capability or credential.
        self._completion_notice: str | None = None
        self._lock = threading.RLock()
        self._ops: dict[str, dict[str, Any]] = {}
        self._by_request: dict[str, dict[str, Any]] = {}
        self._targets: dict[str, Path] = {}
        self._selections: dict[str, Path] = {}
        self._generation = 0
        self._retired = False
        # Set when the core reports that the on-disk journal/installation
        # state needs a restart before any new maintenance operation.  The
        # host never terminalizes or retries the core's journal itself.
        self._recovery_required = False
        # Automatic-backup runtime state: at most one scheduled worker at a
        # time, and a stop flag the retirement path sets so no timer or worker
        # outlives the runtime it belongs to.
        self._schedule_lock = threading.RLock()
        self._schedule_thread: threading.Thread | None = None
        self._schedule_stop = threading.Event()
        self._schedule_cancel = threading.Event()
        self._schedule_wake = threading.Event()
        self._schedule_last_plan: dict[str, Any] | None = None
        # Opaque teacher-chosen folders and their resolved paths.  A folder
        # id only lives for this process; the persisted record keeps the
        # non-secret digest so the next launch can re-register on demand.
        self._schedule_folders: dict[str, Path] = {}
        self._schedule_folder_paths: dict[str, Path] = {}
        self._series_store_cache: Any = None

    # -- opaque native selections ---------------------------------------
    def register_target(self, path: str | Path, display_name: str) -> dict[str, str]:
        target_id = secrets.token_urlsafe(18)
        with self._lock:
            self._targets[target_id] = Path(path)
        return {"target_id": target_id, "display_name": display_name}

    def register_selection(
        self, path: str | Path, display_name: str, encrypted: bool
    ) -> dict[str, Any]:
        selection_id = secrets.token_urlsafe(18)
        with self._lock:
            self._selections[selection_id] = Path(path)
        return {
            "selection_id": selection_id,
            "display_name": display_name,
            "encrypted": bool(encrypted),
        }

    def startup_state(self) -> dict[str, Any]:
        if self._retired:
            return {"state": "ready"}
        core = self.restore_core
        recover = getattr(core, "recover", None)
        if callable(recover):
            try:
                result = _public(recover())
                state = result.get("state") if isinstance(result, dict) else None
                if state == "recovery_required":
                    return {
                        "state": "recovery_required",
                        "detail": "上次恢复需要处理，请重启应用并按提示处理",
                    }
            except Exception:
                return {
                    "state": "recovery_required",
                    "detail": "无法确认上次恢复状态，请重启应用",
                }
        return {"state": "ready"}

    def retire(self) -> None:
        # Stop the scheduler first: no tick may start a new backup against a
        # runtime that is being retired.  The join is bounded and the thread
        # is a daemon, so retirement never hangs on it.
        try:
            self.stop_schedule_worker(timeout=5.0)
        except Exception:  # noqa: BLE001 - retirement must still complete
            pass
        import backup_chain

        # The retire flag takes effect inside the shared schedule-store lock,
        # the same mutual-exclusion domain as the scheduled success/failure
        # writers and the settings-update tail.  A writer that already owns
        # the lock finishes its whole read-modify-write first (retire blocks
        # here and only then flips the flag), and every writer that starts
        # afterwards observes the retired state and drops its record: the
        # write and the retirement never interleave across the flag.  Only
        # the flag flip and the op snapshot are serialized - joins, transport
        # teardown and staging sweeps stay outside the lock.
        with self._lock:
            with backup_chain.SCHEDULE_STORE_LOCK:
                self._retired = True
            staged_ops = list(self._ops.values())
            for op in staged_ops:
                if op["kind"] == "restore" and op["phase"] in ("downloading", "verifying"):
                    op["_cancel"].set()
        self._retire_restore_previews(closing=True)
        # A retired host must not leave rebuilt packages behind, even for an
        # operation that never reached a terminal phase.
        for op in staged_ops:
            self._release_staged_work(op)
        self._sweep_managed_staging(retire_all=True)

    # -- WebDAV endpoint / transport --------------------------------------
    def _require_webdav(self) -> None:
        if self.webdav_store is None or self.webdav_work_root is None:
            raise MaintenanceHostError("WEBDAV_UNAVAILABLE", "本机未启用 WebDAV 备份")

    def _require_nextcloud(self) -> None:
        if self.nextcloud_store is None or self.webdav_work_root is None:
            raise MaintenanceHostError(
                "NEXTCLOUD_UNAVAILABLE", "本机未启用 Nextcloud 备份"
            )

    def nextcloud_config(self) -> dict:
        """Display-safe Nextcloud target state (never the password)."""
        if self.nextcloud_store is None:
            return {"available": False, "config": {"configured": False}}
        try:
            return {
                "available": True,
                "config": dict(self.nextcloud_store.status()),
            }
        except Exception:  # noqa: BLE001 - status must stay a value
            return {"available": False, "config": {"configured": False}}

    def save_nextcloud_config(self, *, url, username, password) -> dict:
        """Validate + connect-check + persist the independent Nextcloud target.

        Reuses the exact WebDAV transport and path/credential protections; the
        only difference from the generic target is its own storage directory,
        so a teacher may keep both endpoints with separate credentials.
        """
        self._require_operable()
        self._require_nextcloud()
        import webdav_backup
        import webdav_credentials

        with self._lock:
            if self._active_webdav_operations():
                raise MaintenanceHostError(
                    "NEXTCLOUD_BUSY", "远程备份操作正在进行，请完成后再修改配置"
                )
        try:
            normalized = webdav_credentials.normalize_collection_url(url)
            user = webdav_credentials.validate_username(username)
            secret = webdav_credentials.validate_password(password)
        except webdav_credentials.WebdavCredentialError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        endpoint = webdav_credentials.WebdavEndpoint(
            url=normalized, username=user, password=secret
        )
        try:
            self._webdav_client(endpoint).ensure_collection(timeout=30.0)
        except webdav_backup.WebdavError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        try:
            status = self.nextcloud_store.save(
                url=normalized, username=user, password=secret
            )
        except webdav_credentials.WebdavCredentialError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        return {"ok": True, "config": dict(status)}

    def nextcloud_list_versions(self) -> dict:
        """List recoverable versions of the independent Nextcloud target."""
        self._require_operable()
        self._require_nextcloud()
        import webdav_backup
        import webdav_credentials

        try:
            endpoint = self.nextcloud_store.load()
        except webdav_credentials.WebdavCredentialError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        try:
            versions = self._webdav_client(endpoint).list_versions()
        except webdav_backup.WebdavError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        return {
            "versions": [
                {
                    "name": item.name,
                    "size": item.size,
                    "modified_at": item.modified_at,
                }
                for item in versions
            ],
            "endpoint_fingerprint": self._endpoint_fingerprint(endpoint),
            "config": dict(self.nextcloud_store.status()),
        }

    @staticmethod
    def _endpoint_fingerprint(endpoint) -> str:
        """Stable non-secret identity of one configured endpoint."""
        raw = f"{endpoint.url}\n{endpoint.username}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def _active_webdav_operations(self) -> list[dict[str, Any]]:
        return [
            op
            for op in self._ops.values()
            if (
                op.get("category") == "webdav"
                or self._remote_selections.get(op.get("_selection_id"), {}).get("category") == "webdav"
            )
            and op["phase"] not in _TERMINAL
            and not op.get("_core_retired")
        ]

    def _webdav_client(self, endpoint):
        if self.webdav_client_factory is not None:
            return self.webdav_client_factory(endpoint)
        import webdav_backup

        return webdav_backup.WebdavClient(endpoint)

    def _load_endpoint_from(self, store):
        """Load one configured endpoint from a chosen store (WebDAV/Nextcloud)."""
        import webdav_credentials

        try:
            return store.load()
        except webdav_credentials.WebdavCredentialError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc

    def _load_endpoint(self):
        import webdav_credentials

        try:
            return self.webdav_store.load()
        except webdav_credentials.WebdavCredentialError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc

    def webdav_config(self) -> dict:
        if self.webdav_store is None:
            return {"available": False, "config": {"configured": False}}
        try:
            return {"available": True, "config": dict(self.webdav_store.status())}
        except Exception:  # noqa: BLE001 - status must stay a value
            return {"available": False, "config": {"configured": False}}

    def save_webdav_config(self, *, url, username, password) -> dict:
        """Validate + connect-check + persist one endpoint (synchronous)."""
        self._require_operable()
        self._require_webdav()
        import webdav_backup
        import webdav_credentials

        with self._lock:
            if self._active_webdav_operations():
                raise MaintenanceHostError(
                    "WEBDAV_BUSY", "WebDAV 操作正在进行，请完成后再修改配置"
                )
        try:
            normalized = webdav_credentials.normalize_collection_url(url)
            user = webdav_credentials.validate_username(username)
            secret = webdav_credentials.validate_password(password)
        except webdav_credentials.WebdavCredentialError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        endpoint = webdav_credentials.WebdavEndpoint(
            url=normalized, username=user, password=secret
        )
        try:
            self._webdav_client(endpoint).ensure_collection(timeout=30.0)
        except webdav_backup.WebdavError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        try:
            status = self.webdav_store.save(
                url=normalized, username=user, password=secret
            )
        except webdav_credentials.WebdavCredentialError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        return {"ok": True, "config": dict(status)}

    def webdav_list_versions(self) -> dict:
        """List recoverable remote versions (synchronous, bounded)."""
        self._require_operable()
        self._require_webdav()
        import webdav_backup

        endpoint = self._load_endpoint()
        try:
            versions = self._webdav_client(endpoint).list_versions()
        except webdav_backup.WebdavError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        return {
            "versions": [
                {
                    "name": item.name,
                    "size": item.size,
                    "modified_at": item.modified_at,
                }
                for item in versions
            ],
            "endpoint_fingerprint": self._endpoint_fingerprint(endpoint),
            "config": dict(self.webdav_store.status()),
        }

    # -- automatic backup schedule ----------------------------------------
    def forget_credentials(self) -> dict[str, int]:
        """Remove this machine's managed credential files (reset-self only).

        Covers exactly the app's own stores: the generic WebDAV endpoint, the
        separate Nextcloud target, the DPAPI-protected schedule password and the
        schedule itself, plus the AI key chain in the shared credential root.
        It never touches an external file, an export, a backup package, a remote
        backup version or the teacher's own Nextcloud tasks — only this app's
        stored links.  Each store is independent, so one failure is reported as
        its own count and never blocks the others.
        """
        forgotten: dict[str, int] = {}
        for name, store in (
            ("webdav", self.webdav_store),
            ("nextcloud", self.nextcloud_store),
        ):
            if store is None:
                continue
            try:
                store.clear()
                forgotten[name] = 1
            except Exception:  # noqa: BLE001 - per-store best effort
                forgotten[name] = 0
        if self.schedule_secret_store is not None:
            try:
                self.schedule_secret_store.clear()
                forgotten["backup_schedule_password"] = 1
            except Exception:  # noqa: BLE001
                forgotten["backup_schedule_password"] = 0
        if self.schedule_store is not None:
            try:
                path = getattr(self.schedule_store, "config_path", None)
                if path is not None and path.is_file():
                    path.unlink()
                forgotten["backup_schedule"] = 1
            except Exception:  # noqa: BLE001
                forgotten["backup_schedule"] = 0
        root = getattr(self.schedule_store, "credential_root", None)
        runtime = getattr(self.backup_service, "runtime", None)
        if root is None:
            root = getattr(runtime, "credential_root", None)
        if root is not None:
            db_path = getattr(runtime, "db_path", None)
            forgotten["ai_key"] = _forget_ai_keys(
                Path(root), Path(db_path) if db_path else None
            )
        # The optional Nextcloud *tasks* (CalDAV) account is a separate store
        # under the same credential root and is not part of any backup target.
        # Without this the fresh setup would inherit the previous teacher's
        # CalDAV account; the remote tasks themselves are never touched.
        forgotten["todo_sync"] = self._forget_todo_sync_credentials(root)
        return forgotten

    def _forget_todo_sync_credentials(self, root) -> int:
        base = root
        if base is None:
            return 0
        base = Path(base)
        path = base / "todo-sync-store" / "nextcloud.json"
        try:
            if not path.is_file():
                # Nothing stored: report success without touching anything.
                return 1
            # The store enforces the owner-only DACL on delete; reuse it rather
            # than unlinking an arbitrary path ourselves.
            from app.local.todo_sync_credentials import NextcloudCredentialStore

            NextcloudCredentialStore(base).clear()
            return 0 if path.is_file() else 1
        except Exception:  # noqa: BLE001 - best effort, reported as its own count
            return 0

    def _require_schedule(self) -> None:
        if self.schedule_store is None:
            raise MaintenanceHostError(
                "BACKUP_SCHEDULE_UNAVAILABLE", "本机未启用自动备份计划"
            )

    def get_backup_schedule(self) -> dict:
        """Display-safe schedule state; never a path, key or password."""
        if self.schedule_store is None:
            return {"ok": False, "error": {
                "code": "BACKUP_SCHEDULE_UNAVAILABLE",
                "message": "本机未启用自动备份计划",
            }}
        try:
            schedule = self.schedule_store.load()
        except Exception as exc:  # noqa: BLE001 - status must stay a value
            return {"ok": False, "error": {
                "code": getattr(exc, "code", "BACKUP_SCHEDULE_UNREADABLE"),
                "message": getattr(exc, "message", "无法读取自动备份计划"),
            }}
        public = schedule.as_public()
        public["password_available"] = (
            self.schedule_secret_store is not None
            and self.schedule_secret_store.status().get("available") is True
        )
        public["destination_available"] = self._schedule_destination_ready(
            schedule
        )
        return {"ok": True, "schedule": public}

    def _schedule_destination_ready(self, schedule) -> bool:
        if schedule.destination == "webdav":
            return self.webdav_store is not None
        if schedule.destination == "nextcloud":
            return self.nextcloud_store is not None
        return bool(schedule.folder_key)

    def set_backup_schedule(self, payload: object) -> dict:
        """Validate + persist the teacher's schedule choice.

        Fields: ``enabled``, ``destination`` ("local"|"webdav"), ``folder_id``
        (an opaque folder registered by ``choose_backup_schedule_folder``),
        ``local_time`` ("HH:MM"), ``interval_days``, ``full_interval_days``,
        ``password`` (optional: an omitted/empty value keeps the stored one)
        and ``explicit_plaintext`` for a first enable without a password.
        """
        self._require_operable()
        self._require_schedule()
        import backup_chain

        body = payload if isinstance(payload, dict) else {}
        with self._lock:
            if self._active_webdav_operations():
                raise MaintenanceHostError(
                    "WEBDAV_BUSY", "WebDAV 操作正在进行，请完成后再修改计划"
                )
            if any(
                op["phase"] not in _TERMINAL and not op.get("_core_retired")
                for op in self._ops.values()
                if op["kind"] == "backup"
            ):
                raise MaintenanceHostError(
                    "BACKUP_BUSY", "备份正在进行，请完成后再修改计划"
                )
        current = self.schedule_store.load()
        destination = body.get("destination")
        if destination not in ("local", "webdav", "nextcloud"):
            raise MaintenanceHostError(
                "BACKUP_SCHEDULE_INVALID",
                "请选择本地目录、WebDAV 或 Nextcloud",
            )
        if destination == "webdav" and self.webdav_store is None:
            raise MaintenanceHostError(
                "BACKUP_SCHEDULE_UNAVAILABLE", "本机未启用 WebDAV 备份"
            )
        if destination == "nextcloud" and current.destination != "nextcloud":
            # A legacy plan keeps its Nextcloud destination and credentials;
            # creating a new Nextcloud backup plan is retired with the manual
            # Nextcloud target.  The stored plan can still be paused or edited.
            raise MaintenanceHostError(
                "BACKUP_SCHEDULE_TARGET_RETIRED",
                "Nextcloud 备份目标已停用；仅保留原有计划，可暂停或改用本地/WebDAV",
            )
        folder_display = current.folder_display
        folder_key = current.folder_key
        folder_path = current.folder_path
        if destination == "local":
            folder_id = body.get("folder_id")
            if folder_id is not None:
                folder = self._schedule_folders.get(str(folder_id))
                if folder is None:
                    raise MaintenanceHostError(
                        "BACKUP_SCHEDULE_FOLDER_UNKNOWN",
                        "备份目录已失效，请重新选择",
                    )
                folder_key = backup_chain.folder_digest(folder)
                folder_display = folder.name or str(folder)
                folder_path = str(folder)
            elif not folder_key or not folder_path:
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_FOLDER_REQUIRED", "请选择本地备份目录"
                )
        try:
            local_time = backup_chain.BackupSchedule.from_record(
                {
                    **current.as_record(),
                    "local_time": body.get("local_time", current.local_time),
                }
            ).local_time
        except backup_chain.BackupChainError as exc:
            raise MaintenanceHostError(exc.code, exc.message) from exc
        enabled = body.get("enabled")
        enabled = bool(enabled) if isinstance(enabled, bool) else current.enabled
        encrypted = body.get("encrypted")
        if isinstance(encrypted, bool):
            encrypted_choice: bool | None = encrypted
        else:
            encrypted_choice = None
        include_raw = body.get("include_ai_config")
        include_choice: bool | None = (
            include_raw if isinstance(include_raw, bool) else None
        )
        password = body.get("password")
        if encrypted_choice is False and include_choice is True:
            # Refuse before clearing a stored password or writing anything.
            raise MaintenanceHostError(
                "BACKUP_SCHEDULE_INVALID",
                "明文备份计划不能包含 AI 密钥；请改用密码加密或取消该选项",
            )
        if enabled and encrypted_choice is False:
            # An explicit plaintext schedule is allowed only with the same
            # acknowledgement the manual path requires; the stored password
            # is dropped so a later enable cannot silently reuse it.
            if body.get("explicit_plaintext") is not True:
                raise MaintenanceHostError(
                    "PLAINTEXT_NOT_ACKNOWLEDGED",
                    "请确认定时明文备份包含可读业务和照片",
                )
            if self.schedule_secret_store is not None:
                try:
                    self.schedule_secret_store.clear()
                except Exception:  # noqa: BLE001 - clearing is best effort
                    pass
        elif isinstance(password, str) and password:
            if self.schedule_secret_store is None:
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_PASSWORD_UNAVAILABLE",
                    "本机无法保存备份密码",
                )
            try:
                self.schedule_secret_store.save(password)
            except Exception as exc:  # noqa: BLE001 - secret boundary
                raise MaintenanceHostError(
                    getattr(exc, "code", "BACKUP_SCHEDULE_PASSWORD_WRITE_FAILED"),
                    getattr(exc, "message", "无法保存备份密码"),
                ) from exc
        elif enabled and encrypted_choice is True:
            status = (
                self.schedule_secret_store.status()
                if self.schedule_secret_store is not None
                else {"available": False}
            )
            if not status.get("available"):
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_PASSWORD_REQUIRED", "请为加密计划设置密码"
                )
        updated = backup_chain.BackupSchedule.from_record(current.as_record())
        updated.enabled = enabled
        updated.destination = destination
        updated.folder_display = folder_display
        updated.folder_key = folder_key
        updated.folder_path = folder_path
        updated.local_time = local_time
        # Hours are authoritative (2026-11-29).  ``interval_days`` is still
        # accepted from an older page and converted (× 24) when hours are
        # absent, so a mixed old/new client pair keeps a sane interval.  The
        # legacy day field is derived from hours for an older reader.
        hours_value = body.get("interval_hours")
        if hours_value is None:
            hours_value = body.get("interval_days")
            if hours_value is not None and not isinstance(hours_value, bool):
                try:
                    hours_value = int(hours_value) * 24
                except (TypeError, ValueError):
                    hours_value = None
        updated.interval_hours = backup_chain._clamp_int(
            hours_value,
            low=1,
            high=backup_chain.MAX_INTERVAL_HOURS,
            default=current.interval_hours,
        )
        if encrypted_choice is not None:
            updated.encrypted = encrypted_choice
        # Portable AI opt-in (2026-12-05).  It is only valid for an encrypted
        # schedule and the key is sealed with the schedule's own backup
        # password, never with the WebDAV login.  An omitted field preserves
        # the teacher's previous choice so ordinary edits and restarts do not
        # silently drop it; switching to plaintext always clears it.
        if not updated.encrypted:
            if include_choice is True:
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_INVALID",
                    "明文备份计划不能包含 AI 密钥；请改用密码加密或取消该选项",
                )
            updated.include_ai_config = False
        elif include_choice is not None:
            updated.include_ai_config = include_choice
        if enabled and updated.include_ai_config:
            status = (
                self.schedule_secret_store.status()
                if self.schedule_secret_store is not None
                else {"available": False}
            )
            if not status.get("available"):
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_PASSWORD_REQUIRED",
                    "加密计划要包含 AI 密钥，请先设置并保存备份密码",
                )
        # Any changed encryption policy (plaintext <-> encrypted, or a newly
        # saved password) invalidates the previous point as an incremental
        # parent, so the timer must rebase with a fresh FULL point.  The token
        # is random and never derived from the password.
        policy_changed = (
            encrypted_choice is not None
            and encrypted_choice != bool(current.encrypted)
        ) or (isinstance(password, str) and bool(password))
        if policy_changed or not updated.policy_generation:
            updated.policy_generation = secrets.token_urlsafe(12)
        # A teacher-confirmed save resolves any stale failure notice: the plan
        # is now valid (the password was just supplied/validated, or the mode
        # is plaintext).  A genuinely unreadable credential still raises above
        # before reaching this point, so real errors stay visible.
        updated.failure_count = 0
        updated.retry_after_at = None
        updated.last_error = None
        # Every accepted change invalidates results of workers that started
        # under the previous choice (they must not write into the new one);
        # the revision itself is advanced inside the locked tail below.
        try:
            self._save_schedule_update(updated)
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "BACKUP_SCHEDULE_WRITE_FAILED"),
                getattr(exc, "message", "无法保存自动备份计划"),
            ) from exc
        self._schedule_wake.set()
        return self.get_backup_schedule()

    def _save_schedule_update(self, updated) -> None:
        """Atomically commit one settings update under the schedule lock.

        A success point written by a scheduled worker while this settings
        update was validating is merged from the newest committed record -
        a settings update must never erase it - and the revision advances
        from that newest state so any stale worker is refused afterwards.
        Clearing the failure notice stays this caller's explicit decision.
        A host that retires while the update is validating keeps its last
        word: the locked tail refuses instead of writing into a retired
        host's store.
        """
        import backup_chain

        with backup_chain.SCHEDULE_STORE_LOCK:
            if self._retired:
                raise MaintenanceHostError(
                    "HOST_RETIRED", "宿主已退休，请重新打开应用"
                )
            newest = self.schedule_store.load()
            for field in (
                "last_success_at",
                "last_success_name",
                "last_success_destination",
                "last_full_at",
                "last_success_policy",
            ):
                setattr(updated, field, getattr(newest, field))
            updated.revision = int(newest.revision) + 1
            self.schedule_store.save(updated)

    def register_schedule_folder(
        self, path: str | Path, display_name: str
    ) -> dict:
        """Opaque handle for a teacher-chosen local backup directory."""
        folder = Path(path)
        folder_id = secrets.token_urlsafe(18)
        with self._lock:
            self._schedule_folders[folder_id] = folder
        return {"folder_id": folder_id, "display_name": display_name}

    # -- scheduled worker --------------------------------------------------
    def start_schedule_worker(self, *, poll_seconds: float = 30.0) -> bool:
        """Start the single scheduler thread for this host's lifetime.

        The thread only *decides* and starts a normal backup operation; it
        never writes files itself.  It is bound to this host instance, so a
        retired host (restore/reopen or application exit) stops it and no
        timer survives the runtime it belongs to.
        """
        self._require_schedule()
        with self._schedule_lock:
            if self._schedule_thread is not None and self._schedule_thread.is_alive():
                return True
            self._schedule_stop.clear()
            thread = threading.Thread(
                target=self._schedule_loop,
                args=(max(5.0, float(poll_seconds)),),
                name="maintenance-schedule",
                daemon=True,
            )
            self._schedule_thread = thread
            thread.start()
            return True

    def stop_schedule_worker(self, timeout: float = 10.0) -> bool:
        """Confirm the scheduler thread has exited; never leave it running."""
        self._schedule_stop.set()
        self._schedule_wake.set()
        self._schedule_cancel.set()
        thread = None
        with self._schedule_lock:
            thread = self._schedule_thread
            self._schedule_thread = None
        if thread is None:
            return True
        thread.join(timeout=max(0.0, float(timeout)))
        return not thread.is_alive()

    def _schedule_loop(self, poll_seconds: float) -> None:
        while not self._schedule_stop.is_set():
            try:
                self._run_schedule_tick()
            except Exception:  # noqa: BLE001 - the loop must survive one tick
                pass
            self._schedule_wake.wait(poll_seconds)
            self._schedule_wake.clear()

    def _run_schedule_tick(self, *, now=None) -> dict[str, Any] | None:
        """One scheduler decision; returns the started plan when due."""
        if self._retired or self._recovery_required:
            return None
        store = self.schedule_store
        if store is None:
            return None
        try:
            schedule = store.load()
        except Exception:  # noqa: BLE001 - unreadable schedule is not a run
            return None
        if schedule.destination == "nextcloud" and self.nextcloud_store is None:
            # The optional Nextcloud component is absent.  Keep the persisted
            # plan and its protected password untouched, but do not decrypt the
            # password, start a worker, or record a failure/backoff on every
            # tick.  The teacher can explicitly choose local/WebDAV in the
            # panel; that saved plan replaces this destination normally.
            return None
        plan = schedule.plan_next(now=now)
        if plan is None:
            return None
        # A manual backup or restore in progress defers the scheduled run; it
        # is retried on the next tick instead of racing the teacher's work.
        with self._lock:
            if any(
                op["phase"] not in _TERMINAL and not op.get("_core_retired")
                for op in self._ops.values()
                if op["kind"] in ("backup", "restore")
            ):
                return None
        try:
            started = self._start_scheduled_backup(schedule, plan)
        except MaintenanceHostError as exc:
            # A refusal before any worker started is itself a failed attempt:
            # record the reason and back off so the next wakes stay quiet.
            self._record_scheduled_failure(
                exc.code, revision=int(getattr(schedule, "revision", 0) or 0)
            )
            self._schedule_last_plan = {
                "mode": plan["mode"],
                "reason": plan["reason"],
                "error": exc.code,
            }
            return None
        except Exception as exc:  # noqa: BLE001 - never spin on a defect
            self._record_scheduled_failure(
                str(getattr(exc, "code", "") or type(exc).__name__),
                revision=int(getattr(schedule, "revision", 0) or 0),
            )
            self._schedule_last_plan = {
                "mode": plan.get("mode"),
                "reason": plan.get("reason"),
                "error": str(getattr(exc, "code", "") or type(exc).__name__),
            }
            return None
        self._schedule_last_plan = dict(plan)
        return plan

    def _start_scheduled_backup(self, schedule, plan: dict[str, Any]) -> dict:
        """Start one due scheduled backup through the normal operation path."""
        import backup_chain

        # 2026-12-13: every scheduled point is a full backup.  The stored
        # predecessor and encryption policy are irrelevant to a full point.
        mode = "full"
        plan = {**plan, "mode": "full"}
        request_id = f"scheduled-{secrets.token_hex(12)}"
        password: str | None = None
        explicit_plaintext = False
        if schedule.encrypted:
            if self.schedule_secret_store is None:
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_PASSWORD_REQUIRED",
                    "未保存定时备份密码，请重新设置加密密码后再启用",
                )
            try:
                password = self.schedule_secret_store.load()
            except Exception as exc:  # noqa: BLE001 - never downgrade
                stored_code = str(getattr(exc, "code", "") or "")
                if stored_code == "BACKUP_SCHEDULE_PASSWORD_MISSING":
                    # No password stored yet: this is an actionable "please
                    # set one" state, not an unreadable/corrupt record.
                    raise MaintenanceHostError(
                        "BACKUP_SCHEDULE_PASSWORD_REQUIRED",
                        "定时备份密码尚未设置，请在“自动备份计划”中设置加密密码",
                    ) from exc
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_PASSWORD_UNREADABLE",
                    "本机保存的定时备份密码不可用，请重新设置",
                ) from exc
        else:
            # Plaintext schedule: no password is ever needed or loaded, so a
            # missing/cleared secret can never surface here as an error.
            explicit_plaintext = True
        revision = int(getattr(schedule, "revision", 0) or 0)
        # Opt-in portable AI configuration is built fresh for every automatic
        # point (so a rotated provider key is never stale) and only for an
        # encrypted schedule.  A plaintext schedule can never carry the key.
        include_ai_config = bool(
            getattr(schedule, "include_ai_config", False) and schedule.encrypted
        )
        if schedule.destination == "webdav":
            ref = self.start_webdav_backup(
                request_id=request_id,
                password=password,
                explicit_plaintext=explicit_plaintext,
                backup_mode=mode,
                include_ai_config=include_ai_config,
            )
            self._mark_scheduled(ref, plan, revision=revision)
            return ref
        if schedule.destination == "nextcloud":
            ref = self.start_nextcloud_backup(
                request_id=request_id,
                password=password,
                explicit_plaintext=explicit_plaintext,
                backup_mode=mode,
                include_ai_config=include_ai_config,
            )
            self._mark_scheduled(ref, plan, revision=revision)
            return ref
        folder = Path(schedule.folder_path) if schedule.folder_path else None
        if folder is None or not folder.is_absolute():
            raise MaintenanceHostError(
                "BACKUP_SCHEDULE_FOLDER_REQUIRED", "定时备份目录不可用，请重新选择"
            )
        # The mode is decided by the schedule contract (first = full, later =
        # incremental).  An empty/first series is already handled by the
        # worker's own "no usable head becomes full" rule.
        name = backup_chain.stamp_name(
            backup_chain.SCHEDULE_PREFIX,
            secrets.token_hex(16),
        )
        target = folder / name
        target_id = self.register_target(target, name)["target_id"]
        ref = self.start_backup(
            request_id=request_id,
            target_id=target_id,
            password=password,
            explicit_plaintext=explicit_plaintext,
            backup_mode=mode,
            include_ai_config=include_ai_config,
        )
        self._mark_scheduled(ref, plan, revision=revision)
        return ref

    def _mark_scheduled(
        self, ref: dict[str, Any], plan: dict[str, Any], *, revision: int = 0
    ) -> None:
        with self._lock:
            op = self._ops.get(str(ref.get("operation_id") or ""))
            if op is not None:
                op["_scheduled"] = True
                op["_scheduled_mode"] = plan.get("mode")
                op["_schedule_revision"] = int(revision)

    def _recorded_local_head(self, folder: Path) -> dict[str, Any] | None:
        """A recorded head is usable only while its file is still present."""
        series = self._series_store()
        try:
            head = series.load().get(
                self._series_key(folder)
            )
        except Exception:  # noqa: BLE001 - treat unreadable as no baseline
            return None
        if not head:
            return None
        name = str(head.get("name") or "")
        try:
            import backup_chain

            backup_chain.safe_package_name(name)
        except Exception:  # noqa: BLE001 - untrusted recorded value
            return None
        return head if (Path(folder) / name).is_file() else None

    def _has_recorded_head(self, folder: Path) -> bool:
        """True only for a *usable* head; a broken one still refuses."""
        return self._recorded_local_head(Path(folder)) is not None

    # -- managed download staging -----------------------------------------
    def _work_area(self, kind: str):
        from app.local import backup_fs, credentials

        try:
            credentials._ensure_unmanaged_parents(self.webdav_work_root)
            return backup_fs.PrivateWorkArea(self.webdav_work_root, kind)
        except Exception as exc:  # noqa: BLE001 - staging is a hard precondition
            raise MaintenanceHostError(
                "WEBDAV_STAGING_FAILED", "无法创建 WebDAV 暂存目录"
            ) from exc

    def _sweep_managed_staging(
        self,
        *,
        version_change: bool = False,
        retire_all: bool = False,
    ) -> None:
        """Drop downloaded staging only when it is no longer needed.

        - A selection referenced by a non-terminal operation (verifying,
          preview, confirm/password retry) stays.
        - A selection handed to the panel but not yet used stays, bounded to
          the most recent few (a new download/list refresh is a version change
          and drops the others).
        - A selection whose operation reached a terminal state, a version
          change, or host retirement removes the private staging tree.
        """
        with self._lock:
            if not self._managed_selections:
                return
            active = {
                op.get("_selection_id")
                for op in self._ops.values()
                if op["phase"] not in _TERMINAL and not op.get("_core_retired")
            }
            stale: list[str] = []
            handed: list[str] = []
            for selection_id in list(self._managed_selections):
                if selection_id in active:
                    continue
                if (
                    retire_all
                    or version_change
                    or selection_id in self._managed_consumed
                ):
                    stale.append(selection_id)
                    continue
                handed.append(selection_id)
            if len(handed) > _MAX_HANDED_SELECTIONS:
                stale.extend(handed[: len(handed) - _MAX_HANDED_SELECTIONS])
            # Decide and detach under the same lock hold: a worker beginning a
            # valid verify between the decision and the removal would otherwise
            # lose its package to a stale decision.
            removed = []
            for selection_id in stale:
                work = self._managed_selections.pop(selection_id, None)
                self._selections.pop(selection_id, None)
                self._remote_selections.pop(selection_id, None)
                self._managed_consumed.discard(selection_id)
                if work is not None:
                    removed.append(work)
        for work in removed:
            try:
                work.cleanup()
            except Exception:  # noqa: BLE001 - cleanup never masks a result
                pass

    def _retire_operation_selection(self, op: dict[str, Any]) -> None:
        """Mark the selection of a terminal operation as consumed."""
        with self._lock:
            if op["phase"] in _TERMINAL:
                selection_id = op.get("_selection_id")
                if selection_id:
                    self._managed_consumed.add(selection_id)
        self._release_staged_work(op)

    def _release_staged_work(self, op: dict[str, Any]) -> None:
        """Clean one operation's rebuilt package once it is really finished.

        The staging must live from preview until ``core.prepare`` has read it
        (at confirm time), so it is released only when the operation is
        terminal, cancelled, or the host is retiring.
        """
        with self._lock:
            if op["phase"] not in _TERMINAL and op["phase"] != "password" and not self._retired:
                return
            work = op.pop("_staged_work", None)
            op.pop("_staged_package", None)
        if work is not None:
            try:
                work.cleanup()
            except Exception:  # noqa: BLE001 - cleanup never masks a result
                pass

    def release_webdav_selection(self, selection_id: object) -> dict:
        """Release one handed-to-UI staging selection (cancel/close)."""
        if not isinstance(selection_id, str) or not selection_id:
            return {"released": False}
        with self._lock:
            for op in self._ops.values():
                if (
                    op.get("_selection_id") == selection_id
                    and op["phase"] not in _TERMINAL
                    and not op.get("_core_retired")
                ):
                    return {"released": False, "reason": "in_use"}
            work = self._managed_selections.pop(selection_id, None)
            self._selections.pop(selection_id, None)
            self._remote_selections.pop(selection_id, None)
            self._managed_consumed.discard(selection_id)
        if work is not None:
            try:
                work.cleanup()
            except Exception:  # noqa: BLE001 - cleanup is best effort
                pass
        return {"released": work is not None}

    # -- incremental chain -------------------------------------------------
    def _require_incremental(self) -> None:
        if self.incremental_module is None:
            raise MaintenanceHostError(
                "BACKUP_INCREMENTAL_UNAVAILABLE", "本机未启用增量备份"
            )

    def _incremental_parent(
        self, mode: str, folder: Path, password: str | None
    ) -> dict[str, Any] | None:
        """Resolve this series' last successful point.

        Three distinct states, never conflated:

        * **empty series** — nothing was ever successfully written here, so an
          incremental request is satisfied by creating the first *full* point
          (returned as ``None``; the caller reports the actual mode);
        * **usable head** — a recorded name whose file is present and legal;
        * **broken chain** — a head is recorded but its file is missing,
          unreadable or malformed.  That is a controlled refusal: the teacher
          must create a new full point explicitly, and the host never quietly
          starts a second, unrelated series.
        """
        if mode != "incremental":
            return None
        if self.schedule_store is None:
            raise MaintenanceHostError(
                "BACKUP_SCHEDULE_UNAVAILABLE", "本机未启用备份计划记录"
            )
        series = self._series_store()
        key = self._series_key(folder)
        try:
            head = series.load().get(key)
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "BACKUP_SERIES_UNREADABLE"),
                getattr(exc, "message", "无法读取备份链记录"),
            ) from exc
        if not head:
            return None
        name = str(head.get("name") or "")
        try:
            import backup_chain

            # A local folder may hold a teacher-renamed full point (e.g.
            # 「手动完整快照.kgmbackup」); only the strict remote publication
            # pattern is WebDAV-specific.
            backup_chain.safe_package_name(name)
        except Exception as exc:  # noqa: BLE001 - recorded value is untrusted
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN",
                "上次备份记录不可用；请重新创建一次完整备份",
            ) from exc
        if not (Path(folder) / name).is_file():
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN",
                "上次备份文件已不在所选目录；请重新创建一次完整备份",
            )
        # The same budget bounds creating and restoring, and creating is
        # allowed one fewer position than restoring: the deepest chain the
        # product can write is still readable.  The existing walk reports the
        # depth, so no ancestor is re-read here.  A refusal happens before
        # anything is published, so the head and folder stay unchanged.
        depth = self._chain_depth(Path(folder), name)
        if depth + 1 > MAX_CHAIN_LAYERS:
            raise MaintenanceHostError(
                "BACKUP_CHAIN_TOO_LONG",
                "该备份系列的增量层数已达上限，无法继续追加；"
                "请手工创建一次新的完整备份后再继续增量备份",
            )
        return head

    def _chain_depth(self, folder: Path, head_name: str) -> int:
        """Number of incremental layers above the full baseline (0 for full)."""
        name = head_name
        seen: set[str] = set()
        depth = 0
        while True:
            if name in seen:
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_CYCLE", "备份版本链出现循环"
                )
            seen.add(name)
            path = Path(folder) / name
            try:
                info = self.incremental_module.inspect_incremental(path)
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_BROKEN",
                    "备份文件无法读取；请重新创建一次完整备份",
                ) from exc
            if info is None:
                return depth
            depth += 1
            if depth > MAX_CHAIN_LAYERS * 2:
                # Already far beyond the budget: report it as too long rather
                # than walking an adversarial chain forever.
                return depth
            try:
                import backup_chain

                name = backup_chain.safe_package_name(info.get("parent_name"))
            except Exception as exc:  # noqa: BLE001 - untrusted link
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_BROKEN", "增量备份缺少前序版本"
                ) from exc

    def _series_store(self):
        import backup_chain

        if getattr(self, "_series_store_cache", None) is None:
            root = getattr(self.schedule_store, "credential_root", None)
            if root is None:
                raise MaintenanceHostError(
                    "BACKUP_SCHEDULE_UNAVAILABLE", "本机未启用备份计划记录"
                )
            self._series_store_cache = backup_chain.SeriesStore(root)
        return self._series_store_cache

    @staticmethod
    def _series_key(folder: Path) -> str:
        """One series per destination folder.

        Teacher decision 2026-11-28 22:00: a manual full point in the same
        destination *is* the next incremental's baseline, so a scheduled run
        and a manual run on one folder share a single head record.  The file
        prefix only distinguishes the two producers in the folder listing.
        """
        import backup_chain

        return f"local:{backup_chain.folder_digest(Path(folder))}"

    def _create_incremental_locked(
        self,
        target: Path,
        *,
        password: str | None,
        cancel: threading.Event,
        op: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write one incremental package next to its parent, then record it.

        The parent is re-verified from disk by the container module, the
        current snapshot is captured through the normal engine, and only a
        fully written package advances the recorded head.
        """
        import backup_chain

        self._require_incremental()
        parent = self._incremental_parent("incremental", target.parent, password)
        assert parent is not None
        parent_name = str(parent["name"])
        work = None
        try:
            from app.local import backup_fs

            work = backup_fs.PrivateWorkArea(
                self._incremental_work_root(), "incremental-host"
            )
            work.__enter__()
            # The recorded head may itself be an incremental layer, so it is
            # materialised back through every local layer to a real full
            # baseline first; passing a delta as ``parent_full`` fails the
            # full-package reader (BACKUP_MAGIC_INVALID).
            baseline_path = self._local_materialize_chain(
                work,
                parent_name,
                folder=target.parent,
                password=password,
                cancel=cancel,
            )
            current_path = work.path / "current-full.kgmbackup"
            snapshot_kwargs: dict[str, Any] = {
                "password": password,
                "cancel": cancel,
                "progress": (
                    (lambda value: self._progress(op, value))
                    if op is not None
                    else None
                ),
            }
            if op is not None:
                ai_portable = self._snapshot_ai_portable(op, password)
                if ai_portable is not None:
                    snapshot_kwargs["ai_portable"] = ai_portable
            snapshot = self.backup_service.create(current_path, **snapshot_kwargs)
            created = self.incremental_module.create_incremental(
                self.backup_service,
                baseline_path,
                current_path,
                target,
                parent_name=parent_name,
                password=password,
                cancel=cancel,
            )
            self._series_store().record(
                self._series_key(target.parent),
                name=target.name,
                kind="incremental",
                destination="local",
                at=str(created.get("created_at") or ""),
            )
            return _backup_created(snapshot, target, kind="incremental")
        finally:
            if work is not None:
                try:
                    work.cleanup()
                except Exception:  # noqa: BLE001 - cleanup never masks a result
                    pass

    def _local_materialize_chain(
        self,
        work,
        head_name: str,
        *,
        folder: Path,
        password: str | None,
        cancel: threading.Event,
        max_layers: int | None = None,
    ) -> Path:
        """Rebuild one local head into a verified full package.

        Walks the recorded chain from the head back to its full baseline
        (each link read from the container's own header), then applies the
        layers in order through ``materialize_incremental``.  A missing file,
        an illegal name or a layer whose identity does not match its parent is
        a broken chain, never a quietly different series.
        """
        import backup_chain

        if max_layers is None:
            max_layers = MAX_CHAIN_LAYERS
        from app.local import backup_fs

        layer_names: list[str] = []
        identities = {}
        name = head_name
        seen: set[str] = set()
        while True:
            if cancel.is_set():
                raise MaintenanceHostError("RESTORE_CANCELED", "恢复已取消")
            if name in seen:
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_CYCLE", "备份版本链出现循环"
                )
            seen.add(name)
            layer_names.append(name)
            if len(layer_names) > max_layers:
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_TOO_LONG",
                    "备份版本链超过可恢复层数；请手工创建一次新的完整备份",
                )
            path = Path(folder) / name
            try:
                with backup_fs.FileLease(path, root=folder) as lease:
                    info = self.incremental_module.inspect_incremental(path)
                    identities[name] = lease.identity
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_BROKEN",
                    "这份增量备份缺少匹配的前序备份。请找齐原来同一组文件，或另选完整备份。",
                ) from exc
            if info is None:
                break
            try:
                name = backup_chain.safe_package_name(info.get("parent_name"))
            except Exception as exc:  # noqa: BLE001 - untrusted link
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_BROKEN", "增量备份缺少前序版本"
                ) from exc
        # Baseline first, then each delta on the previous rebuilt result.
        # Every intermediate full package is released as soon as the next
        # layer has been written and verified, so the workspace never holds
        # more than two full reconstructions at once (the growth was
        # photos × days before).  Only the final result is kept: preview →
        # confirm depends on it.
        names = list(reversed(layer_names))
        rebuilt = self._stage_local_layer(
            work, folder, names[0], index=0, identity=identities[names[0]], cancel=cancel
        )
        for index, layer_name in enumerate(names[1:], start=1):
            delta_path = self._stage_local_layer(
                work, folder, layer_name, index=index, identity=identities[layer_name], cancel=cancel
            )
            target = work.path / f"rebuilt-{index}.kgmbackup"
            try:
                self.incremental_module.materialize_incremental(
                    self.backup_service,
                    rebuilt,
                    delta_path,
                    target,
                    password=password,
                    cancel=cancel,
                )
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise MaintenanceHostError(
                    getattr(exc, "code", "BACKUP_DELTA_INVALID"),
                    getattr(exc, "message", "增量备份无法还原"),
                ) from exc
            # Consumed inputs of *this* work area only: the rebuilt parent and
            # the staged delta.  The caller's originals are never touched.
            self._release_work_file(work, rebuilt, keep=target)
            self._release_work_file(work, delta_path, keep=target)
            rebuilt = target
        return rebuilt

    def _release_work_file(self, work, path: Path, *, keep: Path) -> None:
        """Delete one file this operation created under its own work area.

        Only paths that are (a) inside the private work area, (b) not the file
        the caller still needs, and (c) absent from the caller's own folder
        are removed.  A refusal is swallowed: a leftover private file is a
        cleanup detail, never a reason to fail an otherwise good result.
        """
        try:
            if path == keep:
                return
            candidate = Path(path).resolve(strict=False)
            root = Path(work.path).resolve(strict=False)
            if candidate == root or root not in candidate.parents:
                return
            candidate.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - cleanup never masks a result
            pass

    @staticmethod
    def _require_remote_parent(client, parent: str) -> None:
        incomplete = "当前列表无法核齐前序备份，请保留整组文件，稍后重新检查或从完整的本地目录恢复"
        try:
            versions = client.list_versions()
        except Exception as exc:  # noqa: BLE001 - transport boundary
            code = getattr(exc, "code", "WEBDAV_LIST_FAILED")
            raise MaintenanceHostError(
                code, incomplete if code == "WEBDAV_RESPONSE_INVALID"
                else getattr(exc, "message", "无法读取远端备份列表"),
            ) from exc
        matches = sum(item.name == parent for item in versions)
        if matches == 1:
            return
        if matches or getattr(versions, "truncated", False):
            raise MaintenanceHostError("WEBDAV_RESPONSE_INVALID", incomplete)
        raise MaintenanceHostError(
            "BACKUP_CHAIN_BROKEN",
            "这份增量备份缺少匹配的前序备份。请找齐原来同一组文件，或另选完整备份。",
        )

    def _check_remote_origin(self, origin: dict) -> None:
        store = self.nextcloud_store if origin["category"] == "nextcloud" else self.webdav_store
        current = self._load_endpoint_from(store)
        if current != origin["endpoint"] or self._endpoint_fingerprint(current) != origin["fingerprint"]:
            raise MaintenanceHostError(
                "WEBDAV_ENDPOINT_CHANGED", "远端备份配置已变更，请刷新版本列表后重新选择"
            )

    def _remote_materialize_chain(
        self,
        work,
        head_path: Path,
        *,
        origin: dict[str, Any],
        password: str | None,
        cancel: threading.Event,
        op: dict[str, Any],
        max_layers: int | None = None,
    ) -> Path:
        """Rebuild one *remote* head through its ancestors from the same series.

        The head file is already staged.  Its ancestors are not: they are
        fetched from the endpoint that produced the selection (bound at
        download time, never re-resolved from current configuration), each
        layer authenticated by ``materialize_incremental`` against the
        previous one.  A missing ancestor is a broken chain; nothing live is
        touched and the selection stays usable for a retry.
        """
        import backup_chain

        if max_layers is None:
            max_layers = MAX_CHAIN_LAYERS
        endpoint = origin.get("endpoint")
        if endpoint is None:
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN", "远端备份来源已失效，请重新下载"
            )
        client = self._webdav_client(endpoint)
        layer_paths: list[Path] = [head_path]
        name = str(origin.get("version_name") or head_path.name)
        seen = {name}
        while True:
            try:
                info = self.incremental_module.inspect_incremental(
                    layer_paths[-1]
                )
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise MaintenanceHostError(
                    getattr(exc, "code", "BACKUP_CHAIN_BROKEN"),
                    "远端备份文件无法读取",
                ) from exc
            if info is None:
                break
            try:
                parent = backup_chain.safe_remote_name(info.get("parent_name"))
            except Exception as exc:  # noqa: BLE001 - untrusted link
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_BROKEN", "远端增量备份缺少前序版本"
                ) from exc
            if parent in seen:
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_CYCLE", "远端备份版本链出现循环"
                )
            if len(layer_paths) >= max_layers:
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_TOO_LONG", "远端备份版本链超过上限"
                )
            if cancel.is_set():
                raise MaintenanceHostError("RESTORE_CANCELED", "恢复已取消")
            seen.add(parent)
            self._require_remote_parent(client, parent)
            local = work.path / f"remote-layer-{len(layer_paths)}.kgmbackup"
            fd = work.create_file(local)
            try:
                client.download(
                    parent,
                    local,
                    fd=fd,
                    cancel=cancel,
                    progress=(
                        (lambda value: self._progress(op, value))
                        if op is not None
                        else None
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - transport boundary
                raise MaintenanceHostError(
                    getattr(exc, "code", "WEBDAV_DOWNLOAD_FAILED"),
                    getattr(exc, "message", "无法下载远端备份"),
                ) from exc
            layer_paths.append(local)
        names = list(reversed(layer_paths))
        rebuilt = names[0]
        for index, layer in enumerate(names[1:], start=1):
            target = work.path / f"rebuilt-{index}.kgmbackup"
            try:
                self.incremental_module.materialize_incremental(
                    self.backup_service,
                    rebuilt,
                    layer,
                    target,
                    password=password,
                    cancel=cancel,
                )
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise MaintenanceHostError(
                    getattr(exc, "code", "BACKUP_DELTA_INVALID"),
                    getattr(exc, "message", "远端增量备份无法还原"),
                ) from exc
            # Free the consumed parent and this layer's staged copy.  The
            # originally selected head file is never removed: a wrong password
            # must leave it intact for a retry on the same selection.
            self._release_work_file(work, rebuilt, keep=target)
            if layer != head_path:
                self._release_work_file(work, layer, keep=target)
            rebuilt = target
        return rebuilt

    def _materialize_staged_chain(
        self,
        work,
        head_name: str,
        *,
        download,
        password: str | None,
        cancel: threading.Event,
        max_layers: int | None = None,
    ) -> Path:
        """Rebuild a remote chain whose layers ``download(name) -> Path`` stages.

        Used by the WebDAV upload path so a head that is itself a delta is
        resolved back to a full baseline before it becomes the parent of a new
        incremental layer.
        """
        import backup_chain

        if max_layers is None:
            max_layers = MAX_CHAIN_LAYERS
        layer_paths: list[Path] = []
        name = head_name
        seen: set[str] = set()
        while True:
            if name in seen:
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_CYCLE", "远端备份版本链出现循环"
                )
            seen.add(name)
            if len(layer_paths) >= max_layers:
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_TOO_LONG", "远端备份版本链超过上限"
                )
            if cancel.is_set():
                raise MaintenanceHostError("RESTORE_CANCELED", "恢复已取消")
            staged = download(name)
            try:
                info = self.incremental_module.inspect_incremental(staged)
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_BROKEN", "远端备份文件无法读取"
                ) from exc
            layer_paths.append(staged)
            if info is None:
                break
            try:
                name = backup_chain.safe_remote_name(info.get("parent_name"))
            except Exception as exc:  # noqa: BLE001 - untrusted link
                raise MaintenanceHostError(
                    "BACKUP_CHAIN_BROKEN", "远端增量备份缺少前序版本"
                ) from exc
        names = list(reversed(layer_paths))
        rebuilt = names[0]
        for index, layer in enumerate(names[1:], start=1):
            target = work.path / f"rebuilt-{index}.kgmbackup"
            try:
                self.incremental_module.materialize_incremental(
                    self.backup_service,
                    rebuilt,
                    layer,
                    target,
                    password=password,
                    cancel=cancel,
                )
            except Exception as exc:  # noqa: BLE001 - container boundary
                raise MaintenanceHostError(
                    getattr(exc, "code", "BACKUP_DELTA_INVALID"),
                    getattr(exc, "message", "远端增量备份无法还原"),
                ) from exc
            # Free the consumed parent and its staged delta; without this the
            # upload path kept every earlier rebuilt full package alive, so an
            # eight-layer chain held six full reconstructions on disk.
            self._release_work_file(work, rebuilt, keep=target)
            self._release_work_file(work, layer, keep=target)
            rebuilt = target
        return rebuilt

    def _stage_local_layer(
        self, work, folder: Path, name: str, *, index: int, identity, cancel: threading.Event
    ) -> Path:
        """Copy one local layer into private staging (never mutate the folder)."""
        from app.local import backup_fs

        source = Path(folder) / name
        target = work.path / f"layer-{index}.kgmbackup"
        try:
            with backup_fs.FileLease(source, root=folder) as lease, target.open("xb") as output:
                if lease.identity != identity:
                    raise MaintenanceHostError("RESTORE_PACKAGE_CHANGED", "备份文件已变更，请重新选择")
                while chunk := lease.read(1024 * 1024):
                    if cancel.is_set():
                        raise MaintenanceHostError("RESTORE_CANCELED", "恢复已取消")
                    output.write(chunk)
        except (OSError, backup_fs.BackupPathError) as exc:
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN", "无法暂存备份，请检查原文件和可用空间，保留整组文件。"
            ) from exc
        return target

    def _incremental_work_root(self) -> Path:
        """A host-owned protected staging root, outside every refused root."""
        import backup_chain

        base = getattr(self.schedule_store, "credential_root", None)
        if base is None:
            base = getattr(self.webdav_work_root, "parent", None)
        if base is None:
            raise MaintenanceHostError(
                "BACKUP_WORK_ROOT_UNSAFE", "无法核验增量暂存位置"
            )
        return Path(base).parent / "incremental-work"

    def _webdav_series_head(self, store=None) -> str:
        """The recorded head name of this endpoint's remote series.

        ``store`` selects the target (generic WebDAV by default, or the
        Nextcloud store); the series key is scoped by the endpoint fingerprint
        so the two targets never share a head.

        Raises a controlled refusal when a record exists but is unusable; an
        empty series raises ``BACKUP_CHAIN_NO_BASELINE`` so callers that need
        a parent can say so, while the worker asks ``_webdav_has_head`` first.
        """
        series = self._series_store()
        endpoint = self._load_endpoint_from(store) if store is not None else self._load_endpoint()
        key = f"webdav:{self._endpoint_fingerprint(endpoint)}"
        try:
            head = series.load().get(key)
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "BACKUP_SERIES_UNREADABLE"),
                getattr(exc, "message", "无法读取远端备份链记录"),
            ) from exc
        if not head:
            raise MaintenanceHostError(
                "BACKUP_CHAIN_NO_BASELINE", "远端还没有完整备份"
            )
        name = str(head.get("name") or "")
        try:
            import backup_chain

            backup_chain.safe_remote_name(name)
        except Exception as exc:  # noqa: BLE001 - untrusted recorded value
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN",
                "远端备份记录不可用；请重新创建一次完整备份",
            ) from exc
        return name

    def _webdav_require_head(self, store=None) -> None:
        """Refuse only a *recorded* head that can no longer be used.

        An empty series returns quietly: the operation then creates its first
        full point.  Storage failures propagate so the request is refused
        before any upload starts.
        """
        series = self._series_store()
        endpoint = self._load_endpoint_from(store) if store is not None else self._load_endpoint()
        key = f"webdav:{self._endpoint_fingerprint(endpoint)}"
        try:
            head = series.load().get(key)
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "BACKUP_SERIES_UNREADABLE"),
                getattr(exc, "message", "无法读取远端备份链记录"),
            ) from exc
        if not head:
            return
        try:
            import backup_chain

            backup_chain.safe_remote_name(str(head.get("name") or ""))
        except Exception as exc:  # noqa: BLE001 - untrusted recorded value
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN",
                "远端备份记录不可用；请重新创建一次完整备份",
            ) from exc

    def _webdav_has_head(self, client, store=None) -> bool:
        """True for a usable recorded head; empty is False, broken refuses.

        An *empty* series (nothing ever successfully published to this
        endpoint) may create its first full point.  A recorded head whose
        remote file is gone is a broken chain and must be refused, so the
        host never starts a second, unrelated series behind the teacher's
        back.
        """
        series = self._series_store()
        endpoint = self._load_endpoint_from(store) if store is not None else self._load_endpoint()
        key = f"webdav:{self._endpoint_fingerprint(endpoint)}"
        try:
            head = series.load().get(key)
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "BACKUP_SERIES_UNREADABLE"),
                getattr(exc, "message", "无法读取远端备份链记录"),
            ) from exc
        if not head:
            return False
        try:
            name = str(head.get("name") or "")
            import backup_chain

            backup_chain.safe_remote_name(name)
        except Exception as exc:  # noqa: BLE001 - untrusted recorded value
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN",
                "远端备份记录不可用；请重新创建一次完整备份",
            ) from exc
        try:
            listed = {item.name for item in client.list_versions()}
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "WEBDAV_LIST_FAILED"),
                getattr(exc, "message", "无法读取远端备份列表"),
            ) from exc
        if name not in listed:
            raise MaintenanceHostError(
                "BACKUP_CHAIN_BROKEN",
                "远端上次备份已不存在；请重新创建一次完整备份",
            )
        return True

    def _record_webdav_series(
        self, name: str, *, kind: str, store=None
    ) -> None:
        import backup_chain

        endpoint = self._load_endpoint_from(store) if store is not None else self._load_endpoint()
        key = f"webdav:{self._endpoint_fingerprint(endpoint)}"
        try:
            self._series_store().record(
                key,
                name=name,
                kind=kind,
                destination="webdav",
                at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        except Exception as exc:  # noqa: BLE001 - record is advisory only
            _ = exc

    def _record_scheduled_success(
        self,
        name: str,
        *,
        destination: str,
        full: bool,
        revision: int | None = None,
    ) -> None:
        """Persist the last successful automatic point (never on failure).

        ``revision`` guards the disable/change/retire race: when the teacher
        changed (or disabled) the schedule while this worker ran, the old
        result is dropped instead of being written into the new choice.
        The whole read-modify-write runs under the shared schedule-store lock
        (re-entrant through the store methods), so a concurrent settings
        update, success or failure writer is serialized with this one: the
        guards always see the newest committed record and a stale success can
        never overwrite a newer revision, disable or retire - the retire flag
        itself flips inside the same lock.  A persistence failure never
        retracts the published package, never retries and never merges into
        the terminal ``local_backup`` diagnostics event (one terminal event
        per operation stays the contract, and a schedule-record write failure
        is not a backup failure): it surfaces only as one fixed-code local
        warning log, carrying no path, argument, exception text or teacher
        data.
        """
        store = self.schedule_store
        if store is None or self._retired:
            return
        try:
            import backup_chain

            with backup_chain.SCHEDULE_STORE_LOCK:
                if self._retired:
                    # Retire flip and this write share the lock: reaching
                    # here after the flip means the host is retired - drop.
                    return
                schedule = store.load()
                if (
                    isinstance(revision, int)
                    and revision >= 0
                    and int(schedule.revision) != revision
                ):
                    return
                if not schedule.enabled:
                    return
                schedule.record_success(
                    name=name, destination=destination, full=full
                )
                store.save(schedule)
        except Exception:  # noqa: BLE001 - the package itself is the fact
            # Single fixed code, no dynamic content, no retry: the published
            # package and the terminal ok event stay untouched.
            _LOGGER.warning("BACKUP_SCHEDULE_WRITE_FAILED")

    def _record_scheduled_failure(
        self, code: str | None, *, revision: int | None = None
    ) -> None:
        """Record one failed automatic attempt; never advance the head.

        The whole read-modify-write runs under the shared schedule-store
        lock like the success writer, so guard decisions and the final
        record are committed atomically against every other writer and
        against the retire flag.  A persistence failure of the failure
        record itself surfaces as the same single fixed-code local warning
        (never a second diagnostics event, never a retry).
        """
        store = self.schedule_store
        if store is None or self._retired:
            return
        try:
            import backup_chain

            with backup_chain.SCHEDULE_STORE_LOCK:
                if self._retired:
                    return
                schedule = store.load()
                if (
                    isinstance(revision, int)
                    and revision >= 0
                    and int(schedule.revision) != revision
                ):
                    return
                schedule.record_failure(code or "BACKUP_FAILED")
                store.save(schedule)
        except Exception:  # noqa: BLE001 - record is advisory
            _LOGGER.warning("BACKUP_SCHEDULE_WRITE_FAILED")

    def _record_local_series(self, target: Path, *, kind: str) -> None:
        """Advance this folder's recorded head after a *successful* write.

        A host built without a schedule/series store (a minimal verification
        host) simply keeps no chain record; the package itself is still the
        authoritative result there.  When a store *is* configured, a rejected
        name or an unwritable record is a real failure: silently swallowing it
        would leave the series pointing at an older file while the new package
        already exists, so the next incremental would miss the newest base.
        """
        import backup_chain

        if self.schedule_store is None:
            return
        try:
            backup_chain.safe_package_name(target.name)
        except backup_chain.BackupChainError as exc:
            raise MaintenanceHostError(
                exc.code,
                "备份文件名不能作为本地基线；请使用 .kgmbackup 结尾的单个文件名",
            ) from exc
        try:
            self._series_store().record(
                self._series_key(target.parent),
                name=target.name,
                kind=kind,
                destination="local",
                at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        except Exception as exc:  # noqa: BLE001 - record boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "BACKUP_SERIES_WRITE_FAILED"),
                getattr(exc, "message", "无法更新备份链记录"),
            ) from exc

    def _pause_weekly(self, owner: str) -> None:
        manager = self.weekly_export_manager
        if manager is None:
            return
        try:
            manager.pause(owner=owner)
        except Exception as exc:  # noqa: BLE001 - manager boundary
            code = str(getattr(exc, "code", "WEEKLY_EXPORT_UNAVAILABLE"))
            raise MaintenanceHostError(code, "周计划导出暂时不可用，请稍后重试") from exc

    def _resume_weekly(self, owner: str | None) -> None:
        if not owner:
            return
        manager = self.weekly_export_manager
        if manager is None:
            return
        try:
            manager.resume(owner=owner)
        except Exception:  # noqa: BLE001 - shutdown/finally must not mask primary
            pass

    def _start_worker(
        self,
        op: dict[str, Any],
        thread: threading.Thread,
        weekly_owner: str | None,
    ) -> None:
        """Start one paused worker or terminalize the operation.

        ``Thread.start`` failure means the worker's outer ``finally`` will
        never run.  Release this stage's own weekly owner, mark the operation
        failed and keep it queryable, so a retry is not blocked by a phantom
        active operation.
        """
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001 - host boundary
            self._resume_weekly(weekly_owner)
            with self._lock:
                if op["phase"] not in _TERMINAL:
                    op["phase"] = "error"
                    op["error"] = self._error(
                        "HOST_WORKER_START_FAILED",
                        "维护任务启动失败，请重试",
                    )
            raise MaintenanceHostError(
                "HOST_WORKER_START_FAILED", "维护任务启动失败，请重试"
            ) from exc

    def _require_operable(self) -> None:
        if self._recovery_required:
            raise MaintenanceHostError(
                "RECOVERY_REQUIRED", "上次恢复需要处理，请重启应用"
            )

    def _record_rejection(
        self,
        request_id: str,
        kind: str,
        fingerprint: str,
        exc: "MaintenanceHostError",
        *,
        diag_event: str | None = None,
    ) -> None:
        """Make a rejected start/confirm queryable by the same request id.

        The page may lose the error reply; ``query`` must then resolve the
        request to the same terminal error instead of hanging or resending a
        side effect.  Rejection records never start a worker and never
        overwrite an existing operation.

        When ``diag_event`` names a fixed diagnostics family, the rejection
        is a real teacher-visible failure and is recorded with its fixed
        code only (never a URL, password or path).
        """
        if not request_id:
            return
        with self._lock:
            if request_id in self._by_request:
                return
            self._generation += 1
            committed = exc.code in {
                "RECOVERY_REQUIRED",
                "RESTORE_RECOVERY_REQUIRED",
            }
            op = {
                "request_id": request_id,
                "operation_id": secrets.token_hex(16),
                "generation": self._generation,
                "kind": kind,
                "phase": "error",
                "progress": None,
                "preview": None,
                "protection": None,
                "error": self._error(
                    exc.code, exc.message, committed=committed
                ),
                "cancel_requested": False,
                "stale": False,
                "reopened": False,
                "committed": committed,
                "_cancel": threading.Event(),
                "_preview_obj": None,
                "_prepared": None,
                "_fingerprint": fingerprint,
                "_rejected": True,
            }
            self._ops[op["operation_id"]] = op
            self._by_request[request_id] = op
        if diag_event is not None:
            _diagnostics_record(diag_event, "failed", exc.code)

    def recovery_required(self) -> bool:
        """True when the core journal requires a restart before new work."""
        with self._lock:
            return bool(self._recovery_required)

    def completion_notice(self) -> str | None:
        with self._lock:
            return self._completion_notice

    def _retire_restore_previews(self, *, closing: bool = False) -> None:
        """Release core staging without changing the closing page's last status.

        A retry supersedes password prompts only. Retirement also invalidates
        ready previews, whose tokens can no longer be confirmed.
        """
        phases = ("password", "preview") if closing else ("password",)
        if self.restore_core is None:
            return
        with self._lock:
            candidates = [
                op
                for op in self._ops.values()
                if op["kind"] == "restore"
                and op["phase"] in phases
                and not op.get("_core_retired")
            ]
        for op in candidates:
            try:
                result = self.restore_core.cancel(op["operation_id"])
            except Exception:  # noqa: BLE001 - unknown is not success
                continue
            state = getattr(result, "state", None)
            accepted = bool(getattr(result, "accepted", False))
            if isinstance(result, dict):
                state = result.get("state")
                accepted = bool(result.get("accepted"))
            if state == "canceled" and accepted:
                with self._lock:
                    op["_core_retired"] = True

    def has_active_operation(self) -> bool:
        """True while any maintenance operation is not terminal.

        The window close path uses this to refuse a destroy while a backup or
        restore is still running.  ``wait_host_idle`` must NOT use it: the
        panel would otherwise wait for its own maintenance operation.
        """
        with self._lock:
            return any(
                op["phase"] not in _TERMINAL and not op.get("_core_retired")
                for op in self._ops.values()
            )

    # -- operation lifecycle --------------------------------------------
    @staticmethod
    def _fingerprint(kind: str, payload: dict[str, Any]) -> str:
        raw = json.dumps(
            {"kind": kind, "payload": payload},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _check_request(
        self, request_id: str, kind: str, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        existing = self._by_request.get(request_id)
        if existing is None:
            return None
        if existing.get("_fingerprint") != self._fingerprint(kind, payload):
            raise MaintenanceHostError("REQUEST_CONFLICT", "同一请求 ID 对应了不同操作")
        return existing

    def _new_op(
        self, request_id: str, kind: str, phase: str, fingerprint: str
    ) -> dict[str, Any]:
        self._generation += 1
        operation_id = secrets.token_hex(16)
        op = {
            "request_id": request_id,
            "operation_id": operation_id,
            "generation": self._generation,
            "kind": kind,
            "phase": phase,
            "progress": None,
            "preview": None,
            "protection": None,
            "error": None,
            "cancel_requested": False,
            "stale": False,
            "reopened": False,
            "committed": False,
            "_cancel": threading.Event(),
            "_preview_obj": None,
            "_prepared": None,
            "_fingerprint": fingerprint,
        }
        self._ops[operation_id] = op
        self._by_request[request_id] = op
        return op

    def _ref(self, op: dict[str, Any]) -> dict[str, Any]:
        return {
            "request_id": op["request_id"],
            "operation_id": op["operation_id"],
            "generation": op["generation"],
        }

    def _status(self, op: dict[str, Any]) -> dict[str, Any]:
        return {
            "request_id": op["request_id"],
            "operation_id": op["operation_id"],
            "generation": op["generation"],
            "kind": op["kind"],
            "phase": op["phase"],
            "progress": op["progress"],
            "preview": op["preview"],
            "protection": op["protection"],
            "error": op["error"],
            "selection": op.get("selection"),
            "cancel_requested": op["cancel_requested"],
            "stale": op["stale"],
            "reopened": op["reopened"],
            # Non-fatal notices (fixed keys; never key material or a path).
            "warnings": list(op.get("_warnings") or []),
        }

    @staticmethod
    def _error(code: str, message: str, *, committed: bool = False) -> dict[str, Any]:
        return {
            "code": code,
            "message": message,
            "committed": committed,
            "next_action": "restart_app" if committed else "retry",
        }

    def _mark_switching(self) -> None:
        with self._lock:
            for op in self._ops.values():
                if op["kind"] == "restore" and op["phase"] in (
                    "waiting",
                    "protection",
                ):
                    op["phase"] = "switching"

    def _transition(self, op: dict[str, Any], phase: str, **fields: Any) -> bool:
        """Set a phase/fields under the lock unless the op is already terminal."""
        with self._lock:
            if op["phase"] in _TERMINAL:
                return False
            for key, value in fields.items():
                op[key] = value
            op["phase"] = phase
            return True

    def _progress(self, op: dict[str, Any], value: Any) -> None:
        raw = _public(value)
        if not isinstance(raw, dict):
            return
        stage = str(raw.get("stage") or "")
        message_key = raw.get("message_key") or raw.get("message")
        if (
            stage == "commit"
            and op.get("kind") == "backup"
            and op.get("category") in ("webdav", "nextcloud")
        ):
            stage = "package"
            message_key = "本地备份包准备就绪"
        display_stage = _stage_text(stage)
        display_message = _message_text(
            str(message_key) if message_key else None
        )
        if display_message == display_stage:
            display_message = None
        with self._lock:
            if op["phase"] in _TERMINAL:
                return
            op["_progress_stage"] = stage
            op["_progress_message_key"] = message_key
            if stage == "protection":
                if op["phase"] == "waiting":
                    op["phase"] = "protection"
            elif stage in ("switch", "installed") and self._transport_stopped:
                # The authoritative irreversible boundary is the confirmed
                # stop_transport callback.  A nested protection/verification
                # "verify" before it must stay cancellable.
                if op["phase"] in ("waiting", "protection"):
                    op["phase"] = "switching"
            op["progress"] = {
                "stage": display_stage,
                "message": display_message,
                "done": raw.get("done"),
                "total": raw.get("total"),
                "indeterminate": not (
                    isinstance(raw.get("done"), int)
                    and isinstance(raw.get("total"), int)
                    and raw.get("total", 0) > 0
                ),
            }

    # -- opt-in portable AI configuration (with key) -------------------------
    def _snapshot_ai_portable(
        self, op: dict[str, Any], password: str | None
    ) -> dict[str, Any] | None:
        """Seal the opt-in key *now*, immediately before this snapshot.

        Building it in the worker (after any incremental baseline download)
        means each new full or incremental point carries the provider key as it
        exists at creation time, not one captured when the operation started.
        """
        if not op.get("_include_ai_config"):
            return None
        return self._prepare_ai_portable(include=True, password=password)

    def _prepare_ai_portable(
        self, *, include: bool, password: str | None
    ) -> dict[str, Any] | None:
        """Seal the AI config + provider key for a teacher-opted-in backup.

        Off by default.  Inclusion requires a real backup password: the section
        is sealed under a password-derived key, so a plaintext package can never
        carry the key.  The provider key is read through the local DPAPI chain
        and re-sealed in memory; it never reaches a DTO, log or event.
        """
        if not include:
            return None
        if not isinstance(password, str) or not password:
            raise MaintenanceHostError(
                "AI_PORTABLE_PASSWORD_REQUIRED",
                "包含 AI 密钥的备份必须设置备份密码",
            )
        runtime = getattr(self.backup_service, "runtime", None)
        if runtime is None:
            raise MaintenanceHostError(
                "AI_PORTABLE_UNAVAILABLE", "备份引擎未提供本机档案"
            )
        try:
            from app.local import ai_portable_backup

            import sqlite3

            db_path = Path(runtime.db_path)
            connection = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
            try:
                row = connection.execute(
                    "SELECT id FROM local_profile LIMIT 1"
                ).fetchone()
                profile_id = str(row[0]) if row is not None else None
                state = connection.execute(
                    "SELECT database_uuid FROM local_ai_state LIMIT 1"
                ).fetchone()
                database_uuid = str(state[0]) if state is not None else None
            finally:
                connection.close()
            if not profile_id or not database_uuid:
                raise MaintenanceHostError(
                    "AI_PORTABLE_UNAVAILABLE", "本机尚未配置 AI 账户，未包含密钥"
                )
            section = ai_portable_backup.build_section(
                db_path=db_path,
                profile_id=profile_id,
                database_uuid=database_uuid,
                credential_root=Path(runtime.credential_root),
                password=password,
            )
        except MaintenanceHostError:
            raise
        except Exception as exc:  # noqa: BLE001 - never leak key material
            code = getattr(exc, "code", None)
            if isinstance(code, str) and code.startswith("AI_PORTABLE_"):
                raise MaintenanceHostError(
                    code, getattr(exc, "message", "无法包含 AI 密钥")
                ) from exc
            raise MaintenanceHostError(
                "AI_PORTABLE_UNAVAILABLE", "无法读取本机 AI 密钥，未包含在备份中"
            ) from exc
        if section is None:
            # No provider key configured: nothing to include, and never a silent
            # plaintext fallback.  The backup proceeds without the section.
            return None
        return section

    def start_backup(
        self,
        *,
        request_id: str,
        target_id: str,
        password: str | None,
        explicit_plaintext: bool,
        backup_mode: str = "full",
        include_ai_config: bool = False,
    ) -> dict[str, Any]:
        mode = _backup_mode(backup_mode)
        if include_ai_config and (not isinstance(password, str) or not password):
            raise MaintenanceHostError(
                "AI_PORTABLE_PASSWORD_REQUIRED",
                "包含 AI 密钥的备份必须设置备份密码",
            )
        with self._lock:
            fingerprint = self._fingerprint(
                "backup",
                {
                    "target_id": target_id,
                    "password": password,
                    "explicit_plaintext": bool(explicit_plaintext),
                    "backup_mode": mode,
                    "include_ai_config": bool(include_ai_config),
                },
            )
            existing = self._check_request(request_id, "backup", {
                "target_id": target_id,
                "password": password,
                "explicit_plaintext": bool(explicit_plaintext),
                "backup_mode": mode,
                "include_ai_config": bool(include_ai_config),
            })
            if existing is not None:
                return self._ref(existing)
            try:
                if self._retired:
                    raise MaintenanceHostError("HOST_RETIRED", "宿主已退休，请重新打开应用")
                self._require_operable()
                target = self._targets.get(target_id)
                if target is None:
                    raise MaintenanceHostError("TARGET_UNKNOWN", "备份目标已失效，请重新选择")
                if password is not None:
                    if not isinstance(password, str) or not password:
                        raise MaintenanceHostError("PASSWORD_REQUIRED", "请输入密码；不会自动降级为明文")
                elif not explicit_plaintext:
                    raise MaintenanceHostError("PLAINTEXT_NOT_ACKNOWLEDGED", "请确认明文备份包含可读业务和照片")
                if self.backup_service is None:
                    raise MaintenanceHostError("HOST_CORE_UNAVAILABLE", "备份引擎尚未就绪")
                if mode == "incremental":
                    self._require_incremental()
                    self._incremental_parent(mode, target.parent, password)
            except MaintenanceHostError as exc:
                self._record_rejection(
                    request_id,
                    "backup",
                    fingerprint,
                    exc,
                    diag_event="local_backup",
                )
                raise
            op = self._new_op(request_id, "backup", "creating", fingerprint)
            # The sealed section is built by the worker immediately before
            # each snapshot, so a rotated provider key can never be stale.
            op["_include_ai_config"] = bool(include_ai_config)
            self._sweep_managed_staging()
            owner = f"host:{op['operation_id']}:backup"
            try:
                self._pause_weekly(owner)
            except MaintenanceHostError as exc:
                with self._lock:
                    op["phase"] = "error"
                    op["error"] = self._error(exc.code, exc.message)
                raise
            thread = threading.Thread(
                target=self._run_backup,
                args=(op, target, password, owner, mode),
                name=f"maintenance-backup-{op['operation_id'][:8]}",
                daemon=True,
            )
            self._start_worker(op, thread, owner)
            return self._ref(op)

    def _run_backup(
        self,
        op: dict[str, Any],
        target: Path,
        password: str | None,
        weekly_owner: str,
        mode: str = "full",
    ) -> None:
        try:
            requested = mode
            if mode == "incremental" and not self._has_recorded_head(target.parent):
                # The series is empty, so the contract's first point is full.
                mode = "full"
            if mode == "incremental":
                created = self._create_incremental_locked(
                    target, password=password, cancel=op["_cancel"], op=op
                )
            else:
                create_kwargs: dict[str, Any] = {
                    "password": password,
                    "cancel": op["_cancel"],
                    "progress": lambda value: self._progress(op, value),
                }
                ai_portable = self._snapshot_ai_portable(op, password)
                if ai_portable is not None:
                    create_kwargs["ai_portable"] = ai_portable
                result = self.backup_service.create(target, **create_kwargs)
                created = _backup_created(result, target)
                # The package is already published at this point, so a chain
                # bookkeeping refusal is reported without retracting it: the
                # message tells the teacher the file exists but cannot be the
                # next automatic baseline.
                try:
                    self._record_local_series(target, kind="full")
                except MaintenanceHostError as exc:
                    raise MaintenanceHostError(
                        exc.code,
                        f"备份文件 {target.name} 已生成，但无法记录为备份版本："
                        "请使用 .kgmbackup 结尾的单个文件名",
                    ) from exc
            # Report the mode that actually ran, so the teacher is never told
            # an incremental point was written when a full baseline was made.
            created["requested_mode"] = requested
            created["mode"] = mode
            # A returned create() is the published-success fact: a cancel
            # event set just before the return must never rewrite it to
            # cancelled or delete the already published file.
            if op.get("_scheduled"):
                self._record_scheduled_success(
                    target.name,
                    destination="local",
                    full=mode == "full",
                    revision=op.get("_schedule_revision"),
                )
            # The diagnostics event is recorded *before* the terminal phase is
            # published.  A caller that polls the phase and then inspects the
            # event ring must never race a still-pending write — that race
            # leaked one test's event into the next one.
            _diagnostics_record("local_backup", "ok")
            if not self._transition(
                op,
                "completed",
                committed=True,
                progress=None,
                protection={"display_text": created["display"]},
            ):
                return
        except Exception as exc:  # noqa: BLE001 - host boundary
            code = str(getattr(exc, "code", ""))
            cancelled = code == "LOCAL_BACKUP_CANCELLED" or type(exc).__name__ == "SnapshotCancelled"
            weekly_diagnostic = _weekly_diagnostic_from_exception(exc, code)
            outcome: tuple[str, str | None] | None = None
            with self._lock:
                if op["phase"] in _TERMINAL:
                    outcome = None
                elif cancelled:
                    op["phase"] = "cancelled"
                    outcome = ("canceled", None)
                else:
                    op["phase"] = "error"
                    # AI opt-in refusals carry their own actionable Chinese
                    # text; every other engine failure stays the fixed generic
                    # line so no internal detail leaks into the page.
                    message = "备份失败，当前档案未更改"
                    if code.startswith("AI_PORTABLE_"):
                        candidate = getattr(exc, "message", "")
                        if isinstance(candidate, str) and candidate:
                            message = candidate
                    elif code == "BACKUP_DB_LOGICAL_INVALID":
                        message = _backup_db_validation_message(weekly_diagnostic)
                    op["error"] = self._error(code or "BACKUP_FAILED", message)
                    outcome = ("failed", code or "BACKUP_FAILED")
            if outcome is not None:
                if op.get("_scheduled") and outcome[0] == "failed":
                    self._record_scheduled_failure(
                        outcome[1], revision=op.get("_schedule_revision")
                    )
                _diagnostics_record(
                    "local_backup",
                    outcome[0],
                    outcome[1],
                    weekly_diagnostic=(
                        weekly_diagnostic if outcome[0] == "failed" else None
                    ),
                )
        finally:
            self._resume_weekly(weekly_owner)
            self._sweep_managed_staging()

    def start_webdav_backup(
        self,
        *,
        request_id: str,
        password: str | None,
        explicit_plaintext: bool = False,
        backup_mode: str = "full",
        include_ai_config: bool = False,
    ) -> dict[str, Any]:
        """Create a snapshot locally, then upload it to the generic WebDAV target.

        Per the 2026-11-26 teacher decision the remote package is either
        password-encrypted (the historical default) or an explicitly
        acknowledged plaintext package; the transport itself keeps TLS,
        redirect, path and integrity protections in both modes.

        ``backup_mode`` is still accepted from a stale caller but is ignored:
        every new point is a full package (2026-12-13 decision).  Older
        incremental packages in the collection remain downloadable and
        restorable.
        """
        return self._start_remote_backup(
            store=self.webdav_store,
            category="webdav",
            request_kind="webdav-backup",
            request_id=request_id,
            password=password,
            explicit_plaintext=explicit_plaintext,
            backup_mode=backup_mode,
            include_ai_config=include_ai_config,
        )

    def start_nextcloud_backup(
        self,
        *,
        request_id: str,
        password: str | None,
        explicit_plaintext: bool = False,
        backup_mode: str = "full",
        include_ai_config: bool = False,
    ) -> dict[str, Any]:
        """Same remote backup flow, targeting the independent Nextcloud store."""
        self._require_nextcloud()
        return self._start_remote_backup(
            store=self.nextcloud_store,
            category="nextcloud",
            request_kind="nextcloud-backup",
            request_id=request_id,
            password=password,
            explicit_plaintext=explicit_plaintext,
            backup_mode=backup_mode,
            include_ai_config=include_ai_config,
        )

    def _start_remote_backup(
        self,
        *,
        store,
        category: str,
        request_kind: str,
        request_id: str,
        password: str | None,
        explicit_plaintext: bool,
        backup_mode: str,
        include_ai_config: bool = False,
    ) -> dict[str, Any]:
        """Shared remote backup start for both WebDAV and Nextcloud targets.

        The two targets differ only in which endpoint store is read; the full
        snapshot, upload, TLS/path protections and receipts are identical.
        """
        mode = _backup_mode(backup_mode)
        if include_ai_config and (not isinstance(password, str) or not password):
            raise MaintenanceHostError(
                "AI_PORTABLE_PASSWORD_REQUIRED",
                "包含 AI 密钥的备份必须设置备份密码",
            )
        with self._lock:
            payload = {
                "password": password,
                "explicit_plaintext": bool(explicit_plaintext),
                "backup_mode": mode,
                "include_ai_config": bool(include_ai_config),
            }
            fingerprint = self._fingerprint(request_kind, payload)
            existing = self._check_request(request_id, request_kind, payload)
            if existing is not None:
                return self._ref(existing)
            try:
                if self._retired:
                    raise MaintenanceHostError("HOST_RETIRED", "宿主已退休，请重新打开应用")
                self._require_operable()
                if store is None or self.webdav_work_root is None:
                    raise MaintenanceHostError(
                        "WEBDAV_UNAVAILABLE"
                        if category == "webdav"
                        else "NEXTCLOUD_UNAVAILABLE",
                        "本机未启用远程备份"
                        if category == "webdav"
                        else "本机未启用 Nextcloud 备份",
                    )
                if password is not None:
                    if not isinstance(password, str) or not password:
                        raise MaintenanceHostError(
                            "PASSWORD_REQUIRED", "请输入密码；不会自动降级为明文"
                        )
                elif not explicit_plaintext:
                    raise MaintenanceHostError(
                        "PLAINTEXT_NOT_ACKNOWLEDGED",
                        "请确认明文远端备份包含可读业务和照片",
                    )
                if self.backup_service is None:
                    raise MaintenanceHostError(
                        "HOST_CORE_UNAVAILABLE", "备份引擎尚未就绪"
                    )
                if mode == "incremental":
                    self._require_incremental()
                    # A *recorded but missing* remote head refuses here; an
                    # empty series is allowed and becomes its first full point.
                    self._webdav_require_head(store)
                endpoint = self._load_endpoint_from(store)
            except MaintenanceHostError as exc:
                self._record_rejection(
                    request_id,
                    request_kind,
                    fingerprint,
                    exc,
                    diag_event="webdav_backup",
                )
                raise
            op = self._new_op(request_id, "backup", "creating", fingerprint)
            op["category"] = category
            op["_backup_mode"] = mode
            # The sealed AI section is built by the worker immediately before
            # each snapshot (fresh key at creation time), never in a DTO.
            op["_include_ai_config"] = bool(include_ai_config)
            # The immutable endpoint (with its credentials) lives only in this
            # start method and the worker arguments, never in the long-lived
            # operation registry that the status DTOs expose.
            self._sweep_managed_staging()
            owner = f"host:{op['operation_id']}:{category}-backup"
            try:
                self._pause_weekly(owner)
            except MaintenanceHostError as exc:
                with self._lock:
                    op["phase"] = "error"
                    op["error"] = self._error(exc.code, exc.message)
                raise
            thread = threading.Thread(
                target=self._run_webdav_backup,
                args=(op, password, endpoint, owner, store),
                name=f"maintenance-{category}-backup-{op['operation_id'][:8]}",
                daemon=True,
            )
            self._start_worker(op, thread, owner)
            return self._ref(op)

    def _run_webdav_backup(
        self,
        op: dict[str, Any],
        password: str | None,
        endpoint,
        weekly_owner: str,
        store=None,
    ) -> None:
        work = None
        try:
            work = self._work_area("webdav-backup")
            work.__enter__()
            requested = str(op.get("_backup_mode") or "full")
            client = self._webdav_client(endpoint)
            package_path = work.path / f"{op['operation_id']}.kgmbackup"
            kind = "full"
            if requested == "incremental" and self._webdav_has_head(client, store):
                kind = "incremental"
                head_name = self._webdav_series_head(store)
                layer_index = {"count": 0}

                def download_layer(name: str) -> Path:
                    layer_index["count"] += 1
                    local = work.path / f"layer-{layer_index['count']}.kgmbackup"
                    fd = work.create_file(local)
                    try:
                        client.download(
                            name,
                            local,
                            fd=fd,
                            cancel=op["_cancel"],
                            progress=lambda value: self._progress(op, value),
                        )
                    except Exception as exc:  # noqa: BLE001 - transport boundary
                        raise MaintenanceHostError(
                            getattr(exc, "code", "WEBDAV_DOWNLOAD_FAILED"),
                            getattr(exc, "message", "无法下载远端备份"),
                        ) from exc
                    return local

                baseline = self._materialize_staged_chain(
                    work,
                    head_name,
                    download=download_layer,
                    password=password,
                    cancel=op["_cancel"],
                )
                current_path = work.path / "current-full.kgmbackup"
                snapshot_kwargs: dict[str, Any] = {
                    "password": password,
                    "cancel": op["_cancel"],
                    "progress": lambda value: self._progress(op, value),
                }
                ai_portable = self._snapshot_ai_portable(op, password)
                if ai_portable is not None:
                    snapshot_kwargs["ai_portable"] = ai_portable
                snapshot = self.backup_service.create(current_path, **snapshot_kwargs)
                created = self.incremental_module.create_incremental(
                    self.backup_service,
                    baseline,
                    current_path,
                    package_path,
                    parent_name=head_name,
                    password=password,
                    cancel=op["_cancel"],
                )
                op["_webdav_parent_identity"] = created.get("parent_identity")
            else:
                # An empty series (nothing ever successfully published here)
                # satisfies an incremental request with the contract's first
                # full point; a *recorded* head with no remote file refuses
                # before reaching this branch.
                snapshot_kwargs = {
                    "password": password,
                    "cancel": op["_cancel"],
                    "progress": lambda value: self._progress(op, value),
                }
                ai_portable = self._snapshot_ai_portable(op, password)
                if ai_portable is not None:
                    snapshot_kwargs["ai_portable"] = ai_portable
                snapshot = self.backup_service.create(package_path, **snapshot_kwargs)
            # Publish the full package this operation wrote.
            self._progress(
                op,
                {"stage": "upload", "done": 0, "total": 0, "message": "上传备份"},
            )
            upload = client.upload(
                package_path,
                snapshot.snapshot_id,
                created_at=(snapshot.manifest or {}).get("created_at"),
                cancel=op["_cancel"],
                progress=lambda value: self._progress(op, value),
            )
            # Only a verified publish advances the WebDAV series head: an
            # upload the server could not confirm never becomes a parent.
            if upload.verified:
                self._record_webdav_series(upload.name, kind=kind, store=store)
                if op.get("_scheduled"):
                    self._record_scheduled_success(
                        upload.name,
                        destination="webdav",
                        full=kind == "full",
                        revision=op.get("_schedule_revision"),
                    )
            op["_actual_mode"] = kind
            op["_requested_mode"] = requested
            with self._lock:
                if op["phase"] in _TERMINAL:
                    return
                op["_webdav_version"] = upload.name
                if upload.verified:
                    notice = (
                        f"WebDAV 备份版本：{upload.name}。"
                        "远端已有版本不会被覆盖。"
                    )
                else:
                    # The MOVE succeeded but the server offered no size
                    # confirmation; never present that as byte-verified.
                    notice = (
                        f"WebDAV 备份已发布：{upload.name}，"
                        "但服务器未提供大小核对；请刷新版本列表确认。"
                    )
                op["protection"] = {"display_text": notice}
            if self._transition(op, "completed", committed=True, progress=None):
                _diagnostics_record("webdav_backup", "ok")
            return
        except Exception as exc:  # noqa: BLE001 - host boundary
            code = str(getattr(exc, "code", ""))
            cancelled = code in {
                "LOCAL_BACKUP_CANCELLED",
                "WEBDAV_CANCELLED",
            } or type(exc).__name__ in {"SnapshotCancelled", "WebdavCancelled"}
            remote_name = (
                "Nextcloud"
                if op.get("category") == "nextcloud"
                else "WebDAV"
            )
            if code == "BACKUP_DB_LOGICAL_INVALID":
                weekly_diagnostic = _weekly_diagnostic_from_exception(exc, code)
                message = _backup_db_validation_message(
                    weekly_diagnostic, remote_name=remote_name
                )
            else:
                weekly_diagnostic = None
                message = (
                    getattr(exc, "message", "")
                    or f"{remote_name} 备份失败，当前档案未更改"
                )
            outcome: tuple[str, str | None] | None = None
            with self._lock:
                if op["phase"] in _TERMINAL:
                    outcome = None
                elif cancelled:
                    op["phase"] = "cancelled"
                    outcome = ("canceled", None)
                else:
                    op["phase"] = "error"
                    op["error"] = self._error(code or "WEBDAV_BACKUP_FAILED", message)
                    outcome = ("failed", code or "WEBDAV_BACKUP_FAILED")
            if outcome is not None:
                if op.get("_scheduled") and outcome[0] == "failed":
                    self._record_scheduled_failure(
                        outcome[1], revision=op.get("_schedule_revision")
                    )
                _diagnostics_record(
                    "webdav_backup",
                    outcome[0],
                    outcome[1],
                    weekly_diagnostic=(
                        weekly_diagnostic if outcome[0] == "failed" else None
                    ),
                )
        finally:
            if work is not None:
                try:
                    work.cleanup()
                except Exception:  # noqa: BLE001 - cleanup never masks a result
                    pass
            self._resume_weekly(weekly_owner)
            self._sweep_managed_staging()

    def start_webdav_download(
        self,
        *,
        request_id: str,
        version_name: str,
        endpoint_fingerprint: str,
    ) -> dict[str, Any]:
        """Download one remote version into private staging for local verify.

        ``endpoint_fingerprint`` comes from the version listing the teacher
        selected from; a changed endpoint invalidates that selection instead of
        silently downloading a same-named file from another service.
        """
        return self._start_remote_download(
            store=self.webdav_store,
            category="webdav",
            request_kind="webdav-download",
            request_id=request_id,
            version_name=version_name,
            endpoint_fingerprint=endpoint_fingerprint,
        )

    def start_nextcloud_download(
        self,
        *,
        request_id: str,
        version_name: str,
        endpoint_fingerprint: str,
    ) -> dict[str, Any]:
        """Same staged-download flow, targeting the Nextcloud store."""
        self._require_nextcloud()
        return self._start_remote_download(
            store=self.nextcloud_store,
            category="nextcloud",
            request_kind="nextcloud-download",
            request_id=request_id,
            version_name=version_name,
            endpoint_fingerprint=endpoint_fingerprint,
        )

    def _start_remote_download(
        self,
        *,
        store,
        category: str,
        request_kind: str,
        request_id: str,
        version_name: str,
        endpoint_fingerprint: str,
    ) -> dict[str, Any]:
        with self._lock:
            payload = {
                "version_name": version_name,
                "endpoint_fingerprint": endpoint_fingerprint,
            }
            fingerprint = self._fingerprint(request_kind, payload)
            existing = self._check_request(request_id, request_kind, payload)
            if existing is not None:
                return self._ref(existing)
            try:
                if self._retired:
                    raise MaintenanceHostError("HOST_RETIRED", "宿主已退休，请重新打开应用")
                self._require_operable()
                if store is None or self.webdav_work_root is None:
                    raise MaintenanceHostError(
                        "WEBDAV_UNAVAILABLE"
                        if category == "webdav"
                        else "NEXTCLOUD_UNAVAILABLE",
                        "本机未启用远程备份"
                        if category == "webdav"
                        else "本机未启用 Nextcloud 备份",
                    )
                import webdav_backup

                if not isinstance(version_name, str) or not webdav_backup.FINAL_PATTERN.fullmatch(
                    version_name
                ):
                    raise MaintenanceHostError(
                        "WEBDAV_NAME_INVALID", "所选远端备份名称不合法"
                    )
                endpoint = self._load_endpoint_from(store)
                if (
                    not isinstance(endpoint_fingerprint, str)
                    or not endpoint_fingerprint
                    or endpoint_fingerprint != self._endpoint_fingerprint(endpoint)
                ):
                    raise MaintenanceHostError(
                        "WEBDAV_ENDPOINT_CHANGED",
                        "远端备份配置已变更，请刷新版本列表后重新选择",
                    )
            except MaintenanceHostError as exc:
                self._record_rejection(
                    request_id,
                    request_kind,
                    fingerprint,
                    exc,
                    diag_event="webdav_download",
                )
                raise
            op = self._new_op(request_id, "restore", "downloading", fingerprint)
            op["category"] = category
            # Choosing a version replaces any previous handed-out staging.
            self._sweep_managed_staging(version_change=True)
            owner = f"host:{op['operation_id']}:{category}-download"
            try:
                self._pause_weekly(owner)
            except MaintenanceHostError as exc:
                with self._lock:
                    op["phase"] = "error"
                    op["error"] = self._error(exc.code, exc.message)
                raise
            thread = threading.Thread(
                target=self._run_webdav_download,
                args=(op, version_name, endpoint, owner),
                name=f"maintenance-{category}-download-{op['operation_id'][:8]}",
                daemon=True,
            )
            self._start_worker(op, thread, owner)
            return self._ref(op)

    def _run_webdav_download(
        self,
        op: dict[str, Any],
        version_name: str,
        endpoint,
        weekly_owner: str,
    ) -> None:
        work = None
        try:
            work = self._work_area("webdav-download")
            work.__enter__()
            target = work.path / version_name
            client = self._webdav_client(endpoint)
            fd = work.create_file(target)
            download = client.download(
                version_name,
                target,
                fd=fd,
                cancel=op["_cancel"],
                progress=lambda value: self._progress(op, value),
            )
            selection_id = secrets.token_urlsafe(18)
            cancelled_late = False
            with self._lock:
                if op["phase"] in _TERMINAL:
                    return
                if op["_cancel"].is_set():
                    # The cancel arrived after a complete download: the
                    # staging file is dropped with the work area below.
                    op["phase"] = "cancelled"
                    cancelled_late = True
                else:
                    self._selections[selection_id] = target
                    self._managed_selections[selection_id] = work
                    # Bind the read-only remote origin to this selection: a
                    # later verify must resolve ancestors from *this* endpoint
                    # and series, never from whatever is configured by then.
                    self._remote_selections[selection_id] = {
                        "category": op["category"],
                        "sha256": download.sha256,
                        "endpoint": endpoint,
                        "fingerprint": self._endpoint_fingerprint(endpoint),
                        "version_name": version_name,
                        "staged_path": target,
                    }
                    op["selection"] = {
                        "selection_id": selection_id,
                        "display_name": version_name,
                        "encrypted": bool(
                            getattr(download, "encrypted", True)
                        ),
                    }
                    op["phase"] = "downloaded"
                    op["progress"] = None
            if cancelled_late:
                _diagnostics_record("webdav_download", "canceled")
                return
            work = None  # ownership moved into the managed selection map
            _diagnostics_record("webdav_download", "ok")
            return
        except Exception as exc:  # noqa: BLE001 - host boundary
            code = str(getattr(exc, "code", ""))
            cancelled = code == "WEBDAV_CANCELLED" or type(exc).__name__ == "WebdavCancelled"
            message = getattr(exc, "message", "") or "WebDAV 下载失败，当前档案未更改"
            outcome: tuple[str, str | None] | None = None
            with self._lock:
                if op["phase"] in _TERMINAL:
                    return
                if cancelled:
                    op["phase"] = "cancelled"
                    outcome = ("canceled", None)
                else:
                    op["phase"] = "error"
                    op["error"] = self._error(
                        code or "WEBDAV_DOWNLOAD_FAILED", message
                    )
                    outcome = ("failed", code or "WEBDAV_DOWNLOAD_FAILED")
            if outcome is not None:
                _diagnostics_record("webdav_download", outcome[0], outcome[1])
        finally:
            if work is not None:
                try:
                    work.cleanup()
                except Exception:  # noqa: BLE001 - cleanup never masks a result
                    pass
            self._resume_weekly(weekly_owner)
            self._sweep_managed_staging()

    def start_restore_verify(
        self,
        *,
        request_id: str,
        selection_id: str,
        password: str | None,
    ) -> dict[str, Any]:
        self._retire_restore_previews()
        with self._lock:
            fingerprint = self._fingerprint(
                "restore-verify",
                {"selection_id": selection_id, "password": password},
            )
            existing = self._check_request(
                request_id,
                "restore-verify",
                {"selection_id": selection_id, "password": password},
            )
            if existing is not None:
                return self._ref(existing)
            try:
                if self._retired:
                    raise MaintenanceHostError("HOST_RETIRED", "宿主已退休，请重新打开应用")
                self._require_operable()
                selection = self._selections.get(selection_id)
                if selection is None:
                    raise MaintenanceHostError("SELECTION_UNKNOWN", "备份文件选择已失效，请重新选择")
                if self.restore_core is None:
                    raise MaintenanceHostError("HOST_CORE_UNAVAILABLE", "恢复核心尚未就绪")
                if password is not None and (not isinstance(password, str) or not password):
                    raise MaintenanceHostError("PASSWORD_REQUIRED", "请输入备份密码")
            except MaintenanceHostError as exc:
                # A WebDAV-staged selection is one this host downloaded; the
                # restore-family diagnostics stay fine-grained by source.
                source = (
                    "webdav_restore"
                    if selection_id in self._managed_selections
                    else "local_restore"
                )
                self._record_rejection(
                    request_id, "restore", fingerprint, exc, diag_event=source
                )
                raise
            op = self._new_op(
                request_id, "restore", "verifying", fingerprint
            )
            op["_selection_id"] = selection_id
            op["_source"] = (
                "webdav_restore"
                if selection_id in self._managed_selections
                else "local_restore"
            )
            self._sweep_managed_staging()
            owner = f"host:{op['operation_id']}:verify"
            try:
                self._pause_weekly(owner)
            except MaintenanceHostError as exc:
                with self._lock:
                    op["phase"] = "error"
                    op["error"] = self._error(exc.code, exc.message)
                raise
            thread = threading.Thread(
                target=self._run_preview,
                args=(op, selection, password, owner),
                name=f"maintenance-verify-{op['operation_id'][:8]}",
                daemon=True,
            )
            self._start_worker(op, thread, owner)
            return self._ref(op)

    def _run_preview(
        self,
        op: dict[str, Any],
        path: Path,
        password: str | None,
        weekly_owner: str,
    ) -> None:
        staged = None
        try:
            # A selected remote/local file may be an incremental layer.  The
            # restore core only reads full Format 1 packages, so the chain is
            # rebuilt here (into private staging) before verification.
            resolved, staged = self._resolve_selection_for_preview(
                op, Path(path), password=password
            )
            # From this point the core owns a record for this operation id, so
            # a later refusal must be retired through ``core.cancel``.  A
            # failure *before* this line left no core record at all.
            with self._lock:
                if self._retired or op["_cancel"].is_set():
                    op["phase"] = "cancelled"
                    op["_cancelling"] = False
                    return
                op["_core_submitted"] = True
            preview = self.restore_core.preview(
                resolved,
                password,
                operation_id=op["operation_id"],
                cancel=op["_cancel"],
                progress=lambda value: self._progress(op, value),
            )
            late_cancel = False
            with self._lock:
                cancelled = op["_cancel"].is_set() or op.get("_cancelling") is True
                if cancelled or op["phase"] in _TERMINAL:
                    if cancelled:
                        op["phase"] = "cancelled"
                        op["_preview_obj"] = None
                        op["preview"] = None
                        op["progress"] = None
                        late_cancel = True
                else:
                    op["_preview_obj"] = preview
                    op["preview"] = _public(preview)
                    op["phase"] = "preview"
                    op["progress"] = None
                    op["_cancelling"] = False
            if late_cancel:
                # The preview returned after the cancel request.  Ask the core
                # to release its detached verify staging; only a confirmed
                # core cancel may be reported as cancelled.
                result = None
                try:
                    result = self.restore_core.cancel(op["operation_id"])
                except Exception:  # noqa: BLE001 - unknown is never success
                    result = None
                state = getattr(result, "state", None)
                accepted = bool(getattr(result, "accepted", False))
                if isinstance(result, dict):
                    state = result.get("state")
                    accepted = bool(result.get("accepted"))
                with self._lock:
                    if op["phase"] in _TERMINAL:
                        return
                    op["_cancelling"] = False
                    if state == "canceled" and accepted:
                        op["phase"] = "cancelled"
                        op["_preview_obj"] = None
                        op["preview"] = None
                        op["progress"] = None
                    else:
                        # Cancel was not confirmed: the core still owns a
                        # valid preview.  Show it honestly instead of faking
                        # a cancel or discarding the DTO.
                        op["_preview_obj"] = preview
                        op["preview"] = _public(preview)
                        op["phase"] = "preview"
                        op["progress"] = None
                return
        except Exception as exc:  # noqa: BLE001 - host boundary
            code = str(getattr(exc, "code", "RESTORE_VERIFY_FAILED"))
            # An incremental container authenticates its own bytes, so a wrong
            # passphrase there arrives as BACKUP_AUTH_FAILED.  That is the
            # same teacher situation as a full package's WRONG_PASSWORD and
            # must offer a retry on the *same* selection; every other
            # container refusal (missing ancestor, bad link, corruption) keeps
            # its own actionable code and is never shown as a password issue.
            if code in ("BACKUP_AUTH_FAILED", "RESTORE_PASSWORD_INVALID"):
                code = "WRONG_PASSWORD"
            # The core's own message is already a fixed teacher-facing text
            # (no path, URL or credential); surfacing it replaces the old
            # identical "当前档案未更改" line that hid every distinct cause.
            core_message = getattr(exc, "message", "") or ""
            if not _has_cjk(core_message):
                core_message = "备份校验失败，当前档案未更改"
            if code == "BACKUP_PARENT_MISMATCH":
                core_message = "这份增量备份缺少匹配的前序备份。请找齐原来同一组文件，或另选完整备份。"
            elif code == "BACKUP_DELTA_INVALID":
                core_message = "这份增量备份校验失败，请重新取得原文件，或另选完整备份。"
            event = op.get("_source") or "local_restore"
            retire_wrong = False
            with self._lock:
                if op["phase"] in _TERMINAL:
                    return
                if op["_cancel"].is_set() or code in (
                    "RESTORE_CANCELED", "BACKUP_CANCELLED", "WEBDAV_CANCELLED"
                ):
                    op["phase"] = "cancelled"
                    op["_preview_obj"] = None
                    op["preview"] = None
                    op["progress"] = None
                    op["_cancelling"] = False
                    outcome = ("canceled", None)
                elif code == "WRONG_PASSWORD":
                    op["phase"] = "password"
                    op["error"] = self._error("WRONG_PASSWORD", "密码不正确，请重新输入")
                    retire_wrong = True
                    outcome = ("failed", "RESTORE_PASSWORD_INVALID")
                else:
                    op["phase"] = "error"
                    op["error"] = self._error(code, core_message)
                    outcome = ("failed", code or "RESTORE_VERIFY_FAILED")
            _diagnostics_record(event, outcome[0], outcome[1])
            if retire_wrong:
                # A password refusal that happened before the core ever saw the
                # operation (a container authenticates its own bytes during the
                # rebuild) has no core-side record to cancel.  Leaving it
                # un-retired would keep ``has_active_operation`` true forever
                # and permanently block scheduled/manual work, so such an
                # operation is retired here while remaining queryable and while
                # its selection stays usable for a retry.
                if not op.get("_core_submitted"):
                    with self._lock:
                        op["_core_retired"] = True
                elif self.restore_core is not None:
                    try:
                        result = self.restore_core.cancel(op["operation_id"])
                    except Exception:  # noqa: BLE001 - unknown is not success
                        result = None
                    state = getattr(result, "state", None)
                    accepted = bool(getattr(result, "accepted", False))
                    if isinstance(result, dict):
                        state = result.get("state")
                        accepted = bool(result.get("accepted"))
                    if state == "canceled" and accepted:
                        with self._lock:
                            op["_core_retired"] = True
        finally:
            # The rebuilt package must survive until the operation is terminal:
            # ``core.prepare`` (run at confirm time) reads the *same* file and
            # re-checks its original fingerprint. Password retries only need
            # the selected download, never a reconstructed intermediate.
            self._resume_weekly(weekly_owner)
            self._retire_operation_selection(op)
            self._sweep_managed_staging()

    def _resolve_selection_for_preview(
        self, op: dict[str, Any], path: Path, *, password: str | None
    ) -> tuple[Path, Any]:
        """Return a restorable full package for one selected file.

        A full Format 1 package is used as-is (no rebuild, no staging).  An
        incremental layer is rebuilt through its chain into a private work
        area and the caller cleans the area up afterwards.  A broken chain is
        reported as such, so the teacher is told to create a full point rather
        than shown a misleading package error.
        """
        origin = self._remote_selections.get(str(op.get("_selection_id") or ""))
        if origin is not None:
            from app.local import backup_format

            self._check_remote_origin(origin)
            if (
                path != origin["staged_path"]
                or backup_format.sha256_file(path, cancel=op["_cancel"]) != origin["sha256"]
            ):
                raise MaintenanceHostError(
                    "RESTORE_PACKAGE_CHANGED", "已下载的备份文件发生变化，请重新下载"
                )
        # A full package needs no container module, so the module is consulted
        # only when it can actually classify the file.  An unreadable head is
        # reported by the restore core's own reader.
        if self.incremental_module is None:
            return path, None
        try:
            info = self.incremental_module.inspect_incremental(path)
        except Exception as exc:  # noqa: BLE001 - container boundary
            raise MaintenanceHostError(
                getattr(exc, "code", "RESTORE_PACKAGE_INVALID"),
                "所选备份文件无法读取",
            ) from exc
        if info is None:
            return path, None
        from app.local import backup_fs

        work = backup_fs.PrivateWorkArea(
            self._incremental_work_root(), "restore-materialize"
        )
        try:
            work.__enter__()
            if origin is not None:
                # A remote head: ancestors live in the same WebDAV series, not
                # beside the staging file, so they are fetched (and
                # authenticated) from the bound endpoint.
                rebuilt = self._remote_materialize_chain(
                    work,
                    path,
                    origin=origin,
                    password=password,
                    cancel=op["_cancel"],
                    op=op,
                )
            else:
                rebuilt = self._local_materialize_chain(
                    work,
                    path.name,
                    folder=path.parent,
                    password=password,
                    cancel=op["_cancel"],
                )
        except BaseException:
            try:
                work.cleanup()
            except Exception:  # noqa: BLE001 - preserve primary
                pass
            raise
        # Ownership moves to the operation: it stays alive through confirm →
        # prepare → install/preview errors and is cleaned exactly once at a
        # terminal state, on cancel, or on host retirement.
        with self._lock:
            previous = op.get("_staged_work")
            op["_staged_work"] = work
            op["_staged_package"] = rebuilt
        if previous is not None:
            try:
                previous.cleanup()
            except Exception:  # noqa: BLE001 - replacement cleanup only
                pass
        return rebuilt, work

    def confirm_restore(
        self,
        *,
        request_id: str,
        operation_id: str,
        generation: int,
        confirmation_token: str,
    ) -> dict[str, Any]:
        with self._lock:
            fingerprint = self._fingerprint(
                "restore-confirm",
                {
                    "operation_id": operation_id,
                    "generation": generation,
                    "confirmation_token": confirmation_token,
                },
            )
            existing = self._by_request.get(request_id)
            if existing is not None:
                if existing.get("_fingerprint") != fingerprint:
                    raise MaintenanceHostError("REQUEST_CONFLICT", "同一请求 ID 对应了不同操作")
                return self._ref(existing)
            try:
                if self._retired:
                    raise MaintenanceHostError("HOST_RETIRED", "宿主已退休，请重新打开应用")
                self._require_operable()
                op = self._ops.get(operation_id)
                if (
                    op is None
                    or op["kind"] != "restore"
                    or op["generation"] != generation
                    or op["phase"] != "preview"
                    or op.get("_cancelling") is True
                ):
                    raise MaintenanceHostError("PREVIEW_STALE", "预览已失效，请重新校验")
                preview = op.get("preview") or {}
                token = preview.get("preview_id") if isinstance(preview, dict) else None
                if not token or token != confirmation_token:
                    raise MaintenanceHostError("PREVIEW_STALE", "预览已失效，请重新校验")
                origin = self._remote_selections.get(op.get("_selection_id"))
                if origin is not None:
                    self._check_remote_origin(origin)
                if self.restore_core is None:
                    raise MaintenanceHostError("HOST_CORE_UNAVAILABLE", "恢复核心尚未就绪")
            except MaintenanceHostError as exc:
                # A confirm rejection is a real teacher-visible restore
                # failure; record it with the fixed code only.  The source
                # family follows the operation being confirmed when known.
                local = self._ops.get(operation_id)
                self._record_rejection(
                    request_id,
                    "restore",
                    fingerprint,
                    exc,
                    diag_event=(
                        local or {}).get("_source") or "local_restore",
                )
                raise
            op["request_id"] = request_id
            op["_fingerprint"] = fingerprint
            self._by_request[request_id] = op
            op["phase"] = "waiting"
            owner = f"host:{op['operation_id']}:install"
            try:
                self._pause_weekly(owner)
            except MaintenanceHostError as exc:
                with self._lock:
                    op["phase"] = "error"
                    op["error"] = self._error(exc.code, exc.message)
                raise
            thread = threading.Thread(
                target=self._run_install,
                args=(op, owner),
                name=f"maintenance-install-{op['operation_id'][:8]}",
                daemon=True,
            )
            self._start_worker(op, thread, owner)
            return self._ref(op)

    def _record_restore_outcome(
        self, op: dict[str, Any], result: str, code: str | None = None
    ) -> None:
        """Record one restore-family diagnostics outcome (fixed codes only)."""
        _diagnostics_record(op.get("_source") or "local_restore", result, code)

    def _run_install(self, op: dict[str, Any], weekly_owner: str) -> None:
        installed = False
        install_started = False
        with self._lock:
            self._transport_stopped = False
        try:
            prepared = self.restore_core.prepare(
                op["_preview_obj"],
                cancel=op["_cancel"],
                progress=lambda value: self._progress(op, value),
            )
            with self._lock:
                if op["phase"] in _TERMINAL:
                    return
                op["_prepared"] = prepared
                op["phase"] = "protection"
            install_started = True
            result = self.restore_core.install(
                prepared,
                hooks=self.hooks,
                cancel=op["_cancel"],
                progress=lambda value: self._progress(op, value),
            )
            public = _public(result)
            # Carry the install's non-fatal warnings (e.g. an opted-in AI key
            # that could not be re-sealed onto this machine) onto the op so the
            # completed status surfaces them to the panel.  Fixed keys only.
            if isinstance(public, dict):
                install_warnings = public.get("warnings")
                if isinstance(install_warnings, (list, tuple)):
                    with self._lock:
                        op["_warnings"] = [
                            str(item)
                            for item in install_warnings
                            if isinstance(item, str)
                        ]
            state = public.get("state") if isinstance(public, dict) else None
            transport_stopped = bool(self._transport_stopped)
            # The protection copy may already exist even when the install is
            # cancelled/failed after capture; keep its display-safe location
            # visible through the terminal state.
            display = (
                public.get("protection_display_path")
                if isinstance(public, dict)
                else None
            )
            if display:
                with self._lock:
                    if op["phase"] not in _TERMINAL:
                        text = (
                            f"恢复前保护副本：{display}。自动保留，不会自动删除。"
                        )
                        op["protection"] = {"display_text": text}
                        self._completion_notice = text
            if state == "canceled":
                if transport_stopped:
                    # The old server is confirmed dead; do not claim the
                    # teacher can continue on the old page.  The journal is
                    # the authority after restart.
                    with self._lock:
                        self._recovery_required = True
                    if self._transition(
                        op,
                        "error",
                        committed=True,
                        progress=None,
                        error=self._error(
                            "RESTORE_RESTART_REQUIRED",
                            "恢复未完成，请重启应用核对当前档案",
                            committed=True,
                        ),
                    ):
                        self._record_restore_outcome(
                            op, "failed", "RESTORE_RECOVERY_REQUIRED"
                        )
                elif self._transition(op, "cancelled"):
                    self._record_restore_outcome(op, "canceled")
                return
            if state == "recovery_required":
                with self._lock:
                    self._recovery_required = True
                if self._transition(
                    op,
                    "error",
                    committed=True,
                    progress=None,
                    error=self._error(
                        "RESTORE_RECOVERY_REQUIRED",
                        "恢复状态需要处理，请重启应用",
                        committed=True,
                    ),
                ):
                    self._record_restore_outcome(
                        op, "failed", "RESTORE_RECOVERY_REQUIRED"
                    )
                return
            if state == "failed_keep_old":
                # The core reports whether it already closed the engine and
                # changed a live component.  After the transport was stopped
                # the old page cannot continue even when the data is old.
                restart_required = (
                    transport_stopped
                    or (
                        isinstance(public, dict)
                        and public.get("reopen_required") is True
                    )
                )
                if restart_required:
                    with self._lock:
                        self._recovery_required = True
                # Preserve the core's fixed, teacher-actionable failure code
                # (disk space, busy maintenance, source/preparation
                # problems) instead of collapsing every failure into
                # RESTORE_FAILED; the archive state stays accurate (old
                # data kept unless a restart is required).
                warnings = (
                    public.get("warnings")
                    if isinstance(public, dict)
                    else None
                )
                original_code = (
                    str(warnings[0])
                    if isinstance(warnings, (list, tuple)) and warnings
                    else None
                )
                known_codes = {
                    "RESTORE_BUSY": (
                        "恢复维护忙碌（已有恢复/导出/AI 任务进行中），"
                        "当前档案未更改；请稍后重试"
                    ),
                    "RESTORE_STORAGE_UNAVAILABLE": (
                        "恢复所需磁盘空间或存储不可用，当前档案未更改；"
                        "请清理磁盘后重试"
                    ),
                    "RESTORE_SOURCE_INVALID": (
                        "备份来源无效或不完整，当前档案未更改；"
                        "请核对备份文件后重试"
                    ),
                    "RESTORE_PROTECTION_FAILED": (
                        "无法为当前档案创建恢复前保护副本，当前档案未更改；"
                        "请检查磁盘空间和权限后重试"
                    ),
                }
                if restart_required:
                    error_code = "RESTORE_RESTART_REQUIRED"
                    error_message = "恢复未完成，请重启应用核对当前档案"
                    outcome_code = "RESTORE_RECOVERY_REQUIRED"
                elif original_code in known_codes:
                    error_code = original_code
                    error_message = known_codes[original_code]
                    outcome_code = original_code
                else:
                    error_code = "RESTORE_FAILED"
                    error_message = "恢复未完成，当前档案未更改"
                    outcome_code = "RESTORE_INSTALL_FAILED"
                if self._transition(
                    op,
                    "error",
                    committed=restart_required,
                    progress=None,
                    error=self._error(
                        error_code,
                        error_message,
                        committed=restart_required,
                    ),
                ):
                    self._record_restore_outcome(op, "failed", outcome_code)
                return
            if state != "installed_retired":
                # Only the explicit installed_retired result may reopen.
                # Unknown/None/malformed/future states are never success.
                with self._lock:
                    self._recovery_required = True
                if self._transition(
                    op,
                    "error",
                    committed=True,
                    progress=None,
                    error=self._error(
                        "RESTORE_STATE_UNKNOWN",
                        "恢复状态无法确认，请重启应用核查",
                        committed=True,
                    ),
                ):
                    self._record_restore_outcome(
                        op, "failed", "RESTORE_INSTALL_FAILED"
                    )
                return
            installed = True
            with self._lock:
                if op["phase"] in _TERMINAL:
                    return
                op["phase"] = "reopening"
            # The old host must be retired BEFORE core.reopen() exposes the
            # new engine.  Its own read-only status query remains available.
            if self.before_reopen is not None:
                try:
                    self.before_reopen()
                except Exception as exc:  # noqa: BLE001 - host boundary
                    with self._lock:
                        self._recovery_required = True
                    if self._transition(
                        op,
                        "error",
                        committed=True,
                        progress=None,
                        error=self._error(
                            "RESTORE_RESTART_REQUIRED",
                            "宿主退休失败，请重启应用",
                            committed=True,
                        ),
                    ):
                        self._record_restore_outcome(
                            op, "failed", "RESTORE_RECOVERY_REQUIRED"
                        )
                    _ = exc
                    return
            reopen = self.restore_core.reopen()
            reopened = _public(reopen)
            if isinstance(reopened, dict) and reopened.get("state") == "reopened":
                if self.reopen_host is not None:
                    try:
                        outcome = _public(self.reopen_host())
                    except Exception as exc:  # noqa: BLE001 - host boundary
                        outcome = {
                            "state": "reopen_failed",
                            "code": str(
                                getattr(exc, "code", "REOPEN_SEQUENCE_FAILED")
                            ),
                        }
                    if not isinstance(outcome, dict) or outcome.get(
                        "state"
                    ) != "reopened":
                        with self._lock:
                            self._recovery_required = True
                        if self._transition(
                            op,
                            "error",
                            committed=True,
                            progress=None,
                            error=self._error(
                                "REOPEN_FAILED",
                                "资料已恢复，重新打开失败，请重启应用",
                                committed=True,
                            ),
                        ):
                            self._record_restore_outcome(
                                op, "failed", "RESTORE_REOPEN_FAILED"
                            )
                        return
                if self._transition(
                    op,
                    "completed",
                    committed=True,
                    reopened=True,
                    progress=None,
                ):
                    self._record_restore_outcome(op, "ok")
                return
            with self._lock:
                self._recovery_required = True
            if self._transition(
                op,
                "error",
                committed=True,
                progress=None,
                error=self._error(
                    "REOPEN_FAILED",
                    "资料已恢复，重新打开失败，请重启应用",
                    committed=True,
                ),
            ):
                self._record_restore_outcome(
                    op, "failed", "RESTORE_REOPEN_FAILED"
                )
        except Exception as exc:  # noqa: BLE001 - host boundary
            code = str(getattr(exc, "code", "RESTORE_FAILED"))
            transport_stopped = bool(self._transport_stopped)
            with self._lock:
                if op["phase"] in _TERMINAL:
                    return
            if code == "RESTORE_CANCELED":
                if transport_stopped:
                    with self._lock:
                        self._recovery_required = True
                    if self._transition(
                        op,
                        "error",
                        committed=True,
                        progress=None,
                        error=self._error(
                            "RESTORE_RESTART_REQUIRED",
                            "恢复未完成，请重启应用核对当前档案",
                            committed=True,
                        ),
                    ):
                        self._record_restore_outcome(
                            op, "failed", "RESTORE_RECOVERY_REQUIRED"
                        )
                elif self._transition(op, "cancelled"):
                    self._record_restore_outcome(op, "canceled")
                return
            if installed:
                # The switch already completed; only reopening failed.
                with self._lock:
                    self._recovery_required = True
                if self._transition(
                    op,
                    "error",
                    committed=True,
                    progress=None,
                    error=self._error(
                        "REOPEN_FAILED",
                        "资料已恢复，重新打开失败，请重启应用",
                        committed=True,
                    ),
                ):
                    self._record_restore_outcome(
                        op, "failed", "RESTORE_REOPEN_FAILED"
                    )
                return
            if not install_started:
                # prepare failed before any protection/live change.
                if self._transition(
                    op,
                    "error",
                    committed=False,
                    progress=None,
                    error=self._error(
                        code, "恢复未完成，当前档案未更改"
                    ),
                ):
                    self._record_restore_outcome(op, "failed", code)
                return
            # An unexpected install exception may have changed live files
            # before the core could report a bounded state.  Restart is the
            # honest next action; the journal decides on startup.
            with self._lock:
                self._recovery_required = True
            if self._transition(
                op,
                "error",
                committed=True,
                progress=None,
                error=self._error(
                    code, "恢复未完成，请重启应用核对当前档案", committed=True
                ),
            ):
                self._record_restore_outcome(
                    op, "failed", "RESTORE_INSTALL_FAILED"
                )
        finally:
            self._resume_weekly(weekly_owner)
            self._retire_operation_selection(op)
            self._sweep_managed_staging()

    # -- query / cancel --------------------------------------------------
    def _find(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        request_id = payload.get("request_id")
        if isinstance(request_id, str) and request_id:
            return self._by_request.get(request_id)
        operation_id = payload.get("operation_id")
        generation = payload.get("generation")
        op = self._ops.get(str(operation_id or ""))
        if op is None or not isinstance(generation, int) or op["generation"] != generation:
            return None
        return op

    def query(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            op = self._find(payload)
            if op is None:
                return {"state": "unknown"}
            return {"state": "found", "status": self._status(op)}

    def cancel(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            op = self._find(payload)
            if op is None:
                return {"accepted": False, "state": "unknown"}
            if op["phase"] in _TERMINAL or op.get("_core_retired"):
                return {"accepted": False, "state": "completed"}
            if op["phase"] in _TOO_LATE:
                return {"accepted": False, "state": "too_late"}
            op["cancel_requested"] = True
            kind = op["kind"]
            operation_id = op["operation_id"]
            phase = op["phase"]
            if op.get("category") == "webdav" or kind != "restore" or self.restore_core is None:
                op["_cancel"].set()
                # A WebDAV upload/download or backup may already have
                # published/completed before returning; the caller must wait
                # for the real terminal fact.
                return {"accepted": True, "state": "unknown"}
            op["_cancelling"] = True
            op["_cancel"].set()
            if phase == "verifying" and not op.get("_core_submitted"):
                # The chain worker owns the operation until it hands it to the core.
                return {"accepted": True, "state": "unknown"}

        try:
            result = self.restore_core.cancel(operation_id)
        except Exception:  # noqa: BLE001 - unknown is never success
            result = None
        state = getattr(result, "state", None)
        accepted = bool(getattr(result, "accepted", False))
        if isinstance(result, dict):
            state = result.get("state")
            accepted = bool(result.get("accepted"))

        with self._lock:
            if op["phase"] in _TERMINAL:
                op["_cancelling"] = False
                return {"accepted": False, "state": "completed"}
            op["_cancelling"] = False
            if state == "canceled" and accepted:
                # The core retired its preview/prepared staging (or accepted
                # the in-flight cancel).  Only now may the host say cancelled.
                op["phase"] = "cancelled"
                op["preview"] = None
                op["_preview_obj"] = None
                op["progress"] = None
                self._retire_operation_selection(op)
                self._sweep_managed_staging()
                # A teacher-confirmed cancel of a restore verify/install:
                # record the honest outcome (best-effort, own store lock).
                _diagnostics_record(
                    op.get("_source") or "local_restore", "canceled"
                )
                return {"accepted": True, "state": "cancelled"}
            if state == "switching":
                return {"accepted": False, "state": "too_late"}
            if state in {
                "installed_retired",
                "reopened",
                "failed_keep_old",
                "recovery_required",
                "failed",
                "canceled",
            }:
                return {"accepted": False, "state": "completed"}
            # requested / previewing / unknown: the worker or core still owns
            # the outcome.  Never fake a cancel; the page keeps polling.
            _ = phase
            return {"accepted": accepted, "state": "unknown"}
