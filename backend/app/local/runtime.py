"""Local runtime: data directory, schema readiness, engine and sessions.

The host injects the data directory and one launch's host/port/session
token into the app factory; this runtime resolves absolute paths, baselines
or upgrades the SQLite file with real Alembic, and owns the engine.

D2 W1 additions (engineering spec §2-3, §4.1):
- ``.app-runtime.lock`` exclusive file lock on the data root, held for the
  *full runtime lifetime*. Occupation is decided by the OS exclusive handle
  (share mode 0 on a persistent lock file opened with OPEN_ALWAYS), not by
  file existence: a crashed process that leaves a stale ``.app-runtime.lock``
  can still be reopened. A second instance reports
  ``LOCAL_APP_ALREADY_RUNNING``. Release only closes this runtime's own
  handle; the lock file persists across restarts.
- Independent ``credential_root`` (defaults to the Windows local app data
  credentials directory, injected for tests) used by the credential store.
- Cold upgrade: before any known old-library upgrade, probe exclusive
  database occupation, run a consistent SQLite backup (WAL included) with
  ``integrity_check`` / ``foreign_key_check`` and a version/time/hash
  manifest, then upgrade inside one explicit transaction. Unknown revisions
  are refused without backup or migration.
- Managed DB path rejects reparse-point / hardlink aliases on the raw path
  *before* any ``resolve()`` can swallow reparse information; an
  attribute/open/handle query that fails for any reason other than a definite
  "not found" is a safe refusal. The runtime lock is additionally verified
  through the handle actually acquired (attributes, file type, link count).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wtypes
import hashlib
import json
import os
import sqlite3
import threading
import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.local import d1_digest
from app.local.errors import (
    LocalDatabaseStateError,
    LocalStorageError,
    LocalValidationError,
)
from app.local.migrate import (
    D1UpgradeGuard,
    DatabaseInspection,
    alembic_config,
    ensure_local_schema,
    head_revision,
    inspect_database,
)
from app.local.sqlite import (
    DB_FILENAME,
    create_local_engine,
    data_dir_raw,
    resolve_data_dir,
    sqlite_url,
)

_kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32.dll", use_last_error=True)


class _WIN32_FILE_ATTRIBUTE_DATA(ctypes.Structure):
    """64-bit-accurate ``WIN32_FILE_ATTRIBUTE_DATA`` for GetFileAttributesExW."""

    _fields_ = [
        ("dwFileAttributes", wtypes.DWORD),
        ("ftCreationTime", wtypes.FILETIME),
        ("ftLastAccessTime", wtypes.FILETIME),
        ("ftLastWriteTime", wtypes.FILETIME),
        ("nFileSizeHigh", wtypes.DWORD),
        ("nFileSizeLow", wtypes.DWORD),
    ]


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    """64-bit-accurate ``BY_HANDLE_FILE_INFORMATION`` (GetFileInformationByHandle)."""

    _fields_ = [
        ("dwFileAttributes", wtypes.DWORD),
        ("ftCreationTime", wtypes.FILETIME),
        ("ftLastAccessTime", wtypes.FILETIME),
        ("ftLastWriteTime", wtypes.FILETIME),
        ("dwVolumeSerialNumber", wtypes.DWORD),
        ("nFileSizeHigh", wtypes.DWORD),
        ("nFileSizeLow", wtypes.DWORD),
        ("nNumberOfLinks", wtypes.DWORD),
        ("nFileIndexHigh", wtypes.DWORD),
        ("nFileIndexLow", wtypes.DWORD),
    ]


_kernel32.CreateFileW.restype = wtypes.HANDLE
_kernel32.CreateFileW.argtypes = [
    wtypes.LPCWSTR,
    wtypes.DWORD,
    wtypes.DWORD,
    ctypes.c_void_p,
    wtypes.DWORD,
    wtypes.DWORD,
    wtypes.HANDLE,
]

_kernel32.CloseHandle.restype = wtypes.BOOL
_kernel32.CloseHandle.argtypes = [wtypes.HANDLE]

_kernel32.GetFileAttributesExW.restype = wtypes.BOOL
_kernel32.GetFileAttributesExW.argtypes = [
    wtypes.LPCWSTR,
    ctypes.c_int,  # GET_FILEEX_INFO_LEVELS (GetFileExInfoStandard = 0)
    ctypes.POINTER(_WIN32_FILE_ATTRIBUTE_DATA),
]

_kernel32.GetFileInformationByHandle.restype = wtypes.BOOL
_kernel32.GetFileInformationByHandle.argtypes = [
    wtypes.HANDLE,
    ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION),
]

_advapi32.GetNamedSecurityInfoW.restype = wtypes.DWORD
_advapi32.GetNamedSecurityInfoW.argtypes = [
    wtypes.LPCWSTR,
    wtypes.DWORD,
    wtypes.DWORD,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(ctypes.c_void_p),
]

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_ALWAYS = 4
OPEN_EXISTING = 3
GET_FILE_EX_INFO_STANDARD = 0
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

# Win32 error codes used to distinguish "the file certainly does not exist"
# (safe to treat as "no alias") from any other failure (must safely refuse).
ERROR_FILE_NOT_FOUND = 2
ERROR_PATH_NOT_FOUND = 3
ERROR_ACCESS_DENIED = 5

SE_FILE_OBJECT = 1
OWNER_SECURITY_INFORMATION = 0x00000001
GROUP_SECURITY_INFORMATION = 0x00000002
DACL_SECURITY_INFORMATION = 0x00000004

LOCK_FILENAME = ".app-runtime.lock"

# ERROR_SHARING_VIOLATION = 32: another process holds an incompatible share.
ERROR_SHARING_VIOLATION = 32
# ERROR_LOCK_VIOLATION = 33: lock conflict.
ERROR_LOCK_VIOLATION = 33

# Only this runtime's own handle may be closed; never a handle held by
# another process or a stale file left by a crashed instance.
_lock_handle_by_root: dict[str, wtypes.HANDLE] = {}


@dataclass
class _ContinuityCommitCandidate:
    operation_id: str
    transition_key: str
    capability: object | None
    engine_token: object | None
    recovered: bool
    state: str = "pending"
    in_flight_thread: int | None = None
    last_error: str | None = None


def _continuity_transition_key(transition: Any) -> str:
    raw = transition.as_dict() if hasattr(transition, "as_dict") else transition
    if not isinstance(raw, dict):
        raise ValueError("continuity transition object invalid")
    canonical = json.dumps(
        raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_reparse_point(path: Path) -> bool:
    """True if ``path`` itself is a reparse point (junction/symlink).

    Checked on the raw path *before* any ``Path.resolve()`` can swallow
    reparse information. Only a definite "file/path not found" (Win32 error
    2/3) may be treated as "not a reparse point", because such a path simply
    does not exist yet. An access-denied or any other attribute-query failure
    is a safe refusal: an unverifiable path must never be reported as normal.
    """
    if path.is_symlink():
        return True
    info = _WIN32_FILE_ATTRIBUTE_DATA()
    if (
        _kernel32.GetFileAttributesExW(
            str(path), GET_FILE_EX_INFO_STANDARD, ctypes.byref(info)
        )
        == 0
    ):
        error = ctypes.get_last_error()
        if error in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
            return False
        raise LocalValidationError(f"无法读取路径属性 (错误 {error}): {path}")
    return bool(info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT)


def _has_multiple_hard_links(path: Path) -> bool:
    """True if an existing file has more than one hard link (nNumberOfLinks).

    A definite "file/path not found" (Win32 error 2/3) means the file does not
    exist yet, so it cannot be a hardlink alias. Any other open or
    handle-information failure is a safe refusal: a file whose link count
    cannot be verified must never be treated as a normal single-link file.
    """
    handle = _kernel32.CreateFileW(
        str(path),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == INVALID_HANDLE_VALUE:
        error = ctypes.get_last_error()
        if error in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
            return False
        raise LocalValidationError(
            f"无法打开路径校验硬链接 (错误 {error}): {path}"
        )
    try:
        info = _BY_HANDLE_FILE_INFORMATION()
        if not _kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            error = ctypes.get_last_error()
            raise LocalValidationError(
                f"无法读取路径句柄信息 (错误 {error}): {path}"
            )
        return info.nNumberOfLinks > 1
    finally:
        _kernel32.CloseHandle(handle)


def _default_credential_root() -> Path:
    """Windows default: %LOCALAPPDATA%\\KindergartenManager\\credentials.

    Fixed for the installed machine; tests inject a temporary root and must
    never touch the production directory.
    """
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return base / "KindergartenManager" / "credentials"


def _absolute_unresolved(path: Path) -> Path:
    """``expanduser`` and make absolute, but never ``resolve()``.

    The unresolved form keeps junction/symlink reparse information on the raw
    path and its ancestors available to the later alias checks.
    """
    path = path.expanduser()
    if not path.is_absolute():
        path = path.absolute()
    return path


def _backup_timestamp() -> str:
    """UTC stamp used in the backup file name (``YYYYMMDDThhmmssZ``)."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _unique_token() -> str:
    """Random name suffix so two backups in the same second never collide."""
    return os.urandom(8).hex()


def _verify_continuity_state(db_path: Path) -> None:
    from app.local import continuity as continuity_service

    try:
        continuity_service.validate_database_state(db_path)
    except continuity_service.ContinuityStateError as exc:
        raise LocalDatabaseStateError(
            "LOCAL_CONTINUITY_STATE_INVALID",
            "本地档案连续性状态不一致；已暂停写入",
        ) from exc
    except Exception as exc:  # noqa: BLE001 - unreadable state must refuse
        raise LocalDatabaseStateError(
            "LOCAL_CONTINUITY_STATE_INVALID",
            "无法核验本地档案连续性状态；已暂停写入",
        ) from exc


def _write_fd(handle: int, data) -> int:
    """Thin seam over ``os.write`` (kept small so short writes are testable)."""
    return os.write(handle, data)


def _fsync_fd(handle: int) -> None:
    """Thin seam over ``os.fsync`` (kept small so flush failures are testable)."""
    os.fsync(handle)


def _reserve_exclusive(path: Path) -> None:
    """Create ``path`` exclusively; never overwrite an existing backup."""
    try:
        handle = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
    except FileExistsError as exc:
        raise LocalStorageError(f"备份目标已存在，拒绝覆盖: {path.name}") from exc
    except OSError as exc:
        raise LocalStorageError(
            f"无法创建备份文件 (错误 {exc.errno}): {path.name}"
        ) from exc
    os.close(handle)


def _write_exclusive_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to a brand-new file; never overwrite an existing one.

    The whole buffer must be written: positive short writes are advanced
    through a loop, and a zero-progress write, any OS error, or a failed
    ``fsync`` refuses the write instead of leaving a truncated/unflushed
    manifest. The file handle is always closed.
    """
    try:
        handle = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise LocalStorageError(f"清单目标已存在，拒绝覆盖: {path.name}") from exc
    except OSError as exc:
        raise LocalStorageError(
            f"无法创建清单文件 (错误 {exc.errno}): {path.name}"
        ) from exc
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            try:
                count = _write_fd(handle, view[written:])
            except OSError as exc:
                raise LocalStorageError(
                    f"写入备份清单失败 (错误 {exc.errno}): {path.name}"
                ) from exc
            if not count or count < 0:
                raise LocalStorageError("写入备份清单未完成，拒绝迁移")
            written += count
        try:
            _fsync_fd(handle)
        except OSError as exc:
            raise LocalStorageError("备份清单刷盘失败，拒绝迁移") from exc
    finally:
        os.close(handle)


def _acquire_os_lock(lock_path: Path) -> wtypes.HANDLE:
    """Take an OS-exclusive handle on the persistent lock file.

    Opened with OPEN_ALWAYS so a stale lock file left by a crashed process
    is reused, not rejected. Share mode 0 makes the *handle* the exclusion
    unit: a second process attempting the same open gets
    ERROR_SHARING_VIOLATION and we report LOCAL_APP_ALREADY_RUNNING.
    ``FILE_FLAG_OPEN_REPARSE_POINT`` makes the handle refer to the lock path
    itself, so a reparse-point lock is detected on this very handle instead of
    being silently followed.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = _kernel32.CreateFileW(
        str(lock_path),
        GENERIC_READ | GENERIC_WRITE,
        0,  # share mode 0: exclusive
        None,  # not inheritable
        OPEN_ALWAYS,
        FILE_ATTRIBUTE_NORMAL
        | FILE_FLAG_BACKUP_SEMANTICS
        | FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle != INVALID_HANDLE_VALUE:
        return handle
    error = ctypes.get_last_error()
    if error in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION):
        raise LocalDatabaseStateError(
            "LOCAL_APP_ALREADY_RUNNING",
            "本地应用已在运行，数据根已被独占",
        )
    raise LocalDatabaseStateError(
        "LOCAL_APP_ALREADY_RUNNING",
        f"无法取得数据根独占锁 (错误 {error})",
    )


def _release_os_lock(handle: wtypes.HANDLE) -> None:
    """Close only this runtime's own OS handle; never delete the lock file."""
    if handle is not None and handle != INVALID_HANDLE_VALUE:
        try:
            _kernel32.CloseHandle(handle)
        except OSError:
            pass


def _refuse_retired_connection(_dbapi_connection, _record) -> None:
    """Deny a retired SQLAlchemy engine any new DBAPI connection.

    ``Engine.dispose()`` closes the pool but does not make the engine object
    permanently unusable: an old Session can ask it for a new connection.
    The restore boundary therefore retires the old generation explicitly.
    """
    raise RuntimeError("retired local runtime engine cannot reconnect")


def _refuse_retired_creator():
    """Pool creator guard: runs *before* sqlite3 opens/creates any file."""
    raise RuntimeError("retired local runtime engine cannot reconnect")


class LocalRuntime:
    """Owns one data directory and its SQLite engine."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        db_path: str | Path | None = None,
        credential_root: str | Path | None = None,
        upgrade_protection_notice_callback=None,
        upgrade_protection_metadata=None,
    ):
        if db_path is not None:
            raw_db = _absolute_unresolved(Path(db_path))
            raw_data = raw_db.parent
        else:
            raw_data = _absolute_unresolved(data_dir_raw(data_dir))
            raw_db = raw_data / DB_FILENAME

        # Keep the raw, unresolved paths: the alias check runs on them before
        # any resolve() can swallow reparse information, and prepare() re-checks
        # the very same paths in case they were replaced after construction.
        self._raw_data_dir = raw_data
        self._raw_db_path = raw_db

        # Reject reparse/hardlink aliases on the raw data directory, its
        # ancestors and the raw database family *before* resolve().
        self._check_managed_paths()

        self.data_dir = raw_data.resolve()
        self.db_path = raw_db.resolve()

        # Credential root: expanduser + absolute (but *not* resolve) so the
        # store still sees raw reparse information. It is never validated or
        # refused here (spec §3): credential unavailability must not block the
        # application launch. An explicit root and the default root are treated
        # identically.
        if credential_root is not None:
            self.credential_root = _absolute_unresolved(Path(credential_root))
        else:
            self.credential_root = _absolute_unresolved(
                _default_credential_root()
            )
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None
        self._inspection: DatabaseInspection | None = None
        self._lock_handle: wtypes.HANDLE | None = None
        self._lock_path: Path | None = None
        self._owns_lock = False
        # Sessions created through this runtime are tracked only so an
        # explicit engine retirement can close them before the DB family is
        # moved.  They never carry business state into the new generation.
        self._session_lock = threading.RLock()
        self._live_sessions: weakref.WeakSet[Session] = weakref.WeakSet()
        # Runtime-level continuity commit lifecycle.  Engine generation
        # tokens are real objects replaced on every prepare/close/reopen/
        # dispose; a transition is valid only for the exact live engine
        # generation and operation that staged it.  Commit callbacks are
        # serialized with retirement/replacement under the commit gate.
        self._continuity_condition = threading.Condition(threading.RLock())
        self._continuity_commit_gate = threading.RLock()
        self._engine_generation = 0
        self._engine_generation_token: object | None = None
        self._continuity_pending_stage: _ContinuityCommitCandidate | None = None
        self._continuity_candidate: _ContinuityCommitCandidate | None = None
        # Set when the package prompt-bundle sync fails at startup: only the AI
        # prompt endpoints consult it, so the manual path stays fully usable.
        self.prompt_sync_error: str | None = None
        # Best-effort startup repair for persisted calendars written while the
        # pinned library did not yet cover 2027.  It never blocks launch.
        self.calendar_repair_error: str | None = None
        # Installed by the app factory: after a restore swaps the database
        # family, the verified prompt-package cache must be checked and
        # re-applied to the restored heads.  The callback records its own
        # status and never blocks reopen.
        self.prompt_package_restore_hook: object | None = None
        self.prompt_package_service: object | None = None
        # Until a verified package cache is applied, a brand-new profile must
        # seed from the build's built-in defaults.
        self.prompt_package_builtin_only: bool = True
        # Set by the startup restore resolver before migrations/prompt sync.
        self.restore_notice: dict | None = None
        # Safe continuity-switch metadata read from an active restore journal.
        # It contains no package path or device ledger data.
        self.restore_continuity: dict | None = None
        # Fixed per-app weekly export manager and its (launch, scope) binding.
        self.weekly_export_manager: object | None = None
        self._weekly_export_binding: tuple[str, str] | None = None
        self._weekly_export_bind_lock = threading.RLock()
        self.listening_export_manager: object | None = None
        # Optional G2-04 host seams for pre-upgrade notice/metadata.  Normal
        # loading never imports desktop modules; callers may supply actual
        # app_version/source_identity through this mapping/callable.
        self.upgrade_protection_notice_callback = upgrade_protection_notice_callback
        self.upgrade_protection_metadata = upgrade_protection_metadata
        self.upgrade_protection_notice: dict | None = None
        self.upgrade_protection_state: dict | None = None

    @property
    def prepared(self) -> bool:
        return self._engine is not None

    @property
    def current_revision(self) -> str | None:
        """The current local Alembic revision, read-only (D3-U identity)."""
        return (
            self._inspection.current_revision
            if self._inspection is not None
            else None
        )

    @property
    def weekly_export_work_root(self) -> Path:
        return self.data_dir / ".weekly-export-work"

    def bind_weekly_exports(self, *, launch_id: str, session_scope: str):
        """Bind one fixed manager generation; serialized same-runtime handover."""
        if not self.prepared:
            raise RuntimeError("runtime must be prepared before weekly export binding")
        from app.local.weekly_plan_export_service import WeeklyExportManager
        from app.local.errors import LocalWeeklyExportUnavailable

        requested = (str(launch_id), str(session_scope))
        with self._weekly_export_bind_lock:
            current = self.weekly_export_manager
            binding = self._weekly_export_binding
            if current is not None and binding == requested:
                # A closed manager for this exact launch/scope is never
                # re-opened: that would revive authority the scope already
                # retired.
                if bool(getattr(current, "is_closed", False)):
                    raise LocalWeeklyExportUnavailable(
                        details={"reason": "weekly_export_closed"}
                    )
                return current
            if current is not None:
                # Refuse an active old generation BEFORE pause: pause clears
                # previews and advances the epoch, so an active handover must
                # not mutate the old manager at all.
                if not bool(current.wait_idle(timeout=0.0)):
                    raise LocalWeeklyExportUnavailable(
                        details={"reason": "weekly_export_busy"}
                    )
                if not bool(getattr(current, "is_closed", False)):
                    owner = f"factory:{requested[0]}:{requested[1]}"
                    current.pause(owner=owner)
                    try:
                        # Re-check after pause: an activity that entered just
                        # before pause still owns its preview/artifact and
                        # must not be closed underneath.
                        if not bool(current.wait_idle(timeout=0.0)):
                            raise LocalWeeklyExportUnavailable(
                                details={"reason": "weekly_export_busy"}
                            )
                        current.close()
                    except BaseException:
                        try:
                            current.resume(owner=owner)
                        except Exception:  # noqa: BLE001 - preserve primary
                            pass
                        raise
                if not bool(getattr(current, "is_closed", False)) or not bool(
                    current.wait_idle(timeout=0.0)
                ):
                    raise LocalWeeklyExportUnavailable(
                        details={"reason": "weekly_export_not_idle"}
                    )
            manager = WeeklyExportManager(
                self, launch_id=requested[0], session_scope=requested[1]
            )
            self.weekly_export_manager = manager
            self._weekly_export_binding = requested
            return manager

    def _retire_listening_exports(self) -> None:
        manager = self.listening_export_manager
        if manager is not None:
            try:
                manager.retire()
            finally:
                self.listening_export_manager = None

    def _pause_weekly_exports_for_retire(self) -> None:
        manager = self.weekly_export_manager
        if manager is None:
            return
        from app.local.errors import LocalWeeklyExportUnavailable

        owner = f"runtime:{id(self)}"
        manager.pause(owner=owner)
        closed = False
        try:
            if not manager.wait_idle(timeout=60.0):
                manager.resume(owner=owner)
                raise LocalWeeklyExportUnavailable(
                    details={"reason": "weekly_export_busy"}
                )
            manager.close()
            closed = True
        except BaseException:
            try:
                manager.resume(owner=owner)
            except Exception:  # noqa: BLE001 - preserve primary
                pass
            raise
        finally:
            if closed:
                self.weekly_export_manager = None
                self._weekly_export_binding = None

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            raise RuntimeError("LocalRuntime.prepare() has not been called")
        return self._engine

    # ------------------------------------------------------------------
    # Raw-path alias checks (engineering spec §4.1)
    # ------------------------------------------------------------------

    def _check_managed_paths(self) -> None:
        """Safe-refuse reparse/hardlink aliases on the managed paths.

        Covers the raw data directory, its existing ancestors (reparse only)
        and the raw database, ``-wal`` and ``-shm`` files (reparse and link
        count), checked before any ``resolve()``. The lock file is deliberately
        *not* opened here: the runtime lock opens it with share mode 0, so a
        second handle — even a read-attribute probe — would turn a legitimate
        "already running" refusal into a misleading path error. The lock is
        verified through the handle actually acquired (``_validate_lock_handle``).
        """
        for ancestor in (self._raw_data_dir, *self._raw_data_dir.parents):
            self._reject_alias(ancestor)
        db = self._raw_db_path
        for managed in (
            db,
            db.with_name(db.name + "-wal"),
            db.with_name(db.name + "-shm"),
        ):
            self._reject_alias(managed)

    def _reject_alias(self, target: Path) -> None:
        """Raise ``LocalValidationError`` for a reparse/hardlink alias path."""
        if _is_reparse_point(target):
            raise LocalValidationError(
                f"路径不得是重解析点、符号链接或硬链接别名: {target}"
            )
        if _has_multiple_hard_links(target):
            raise LocalValidationError(f"路径不得是硬链接别名: {target}")

    def _validate_lock_handle(self) -> None:
        """Verify the acquired lock through its own handle.

        The lock must be a single-link regular file: not a directory, and not a
        junction, symlink or other reparse point. The check lands on the handle
        actually acquired (opened with ``FILE_FLAG_OPEN_REPARSE_POINT``), never a
        second handle. On failure the caller's cleanup closes this handle.
        """
        handle = self._lock_handle
        info = _BY_HANDLE_FILE_INFORMATION()
        if handle is None or not _kernel32.GetFileInformationByHandle(
            handle, ctypes.byref(info)
        ):
            error = ctypes.get_last_error()
            raise LocalValidationError(f"无法校验运行锁文件属性 (错误 {error})")
        if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
            raise LocalValidationError(
                f"运行锁文件不得是重解析点: {self._lock_path}"
            )
        if info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY:
            raise LocalValidationError(
                f"运行锁路径不是普通文件: {self._lock_path}"
            )
        if info.nNumberOfLinks != 1:
            raise LocalValidationError(
                f"运行锁文件不得是硬链接别名: {self._lock_path}"
            )

    # ------------------------------------------------------------------
    # Exclusive runtime lock (engineering spec §4.1)
    # ------------------------------------------------------------------

    def _acquire_lock(self) -> None:
        """Take the OS-exclusive `.app-runtime.lock` for this lifetime.

        The persistent lock file stays after release; occupation is decided
        by the OS handle, not file existence. Only this runtime's handle is
        ever closed. No per-process re-entrant bypass: two runtimes in the
        same process on the same root both attempt the OS open and one is
        refused (matching production single-instance semantics).
        """
        self._lock_path = self.data_dir / LOCK_FILENAME
        handle = _acquire_os_lock(self._lock_path)
        self._lock_handle = handle
        self._owns_lock = True
        root_key = str(self.data_dir.resolve())
        _lock_handle_by_root[root_key] = handle

    def _release_lock(self) -> None:
        """Close only this runtime's own OS handle; never another's."""
        root_key = str(self.data_dir.resolve())
        if _lock_handle_by_root.get(root_key) is self._lock_handle:
            _lock_handle_by_root.pop(root_key, None)
        _release_os_lock(self._lock_handle)
        self._lock_handle = None
        self._owns_lock = False

    # ------------------------------------------------------------------
    # Cold upgrade guards (engineering spec §2.3)
    # ------------------------------------------------------------------

    def check_database_not_occupied(self) -> None:
        """Probe exclusive database occupation for cold-upgrade safety.

        Raises ``LOCAL_DB_OCCUPIED`` when another process still holds the
        database file. The old instance is never killed; the user must close
        it first.
        """
        if not self.db_path.exists():
            return
        handle = _kernel32.CreateFileW(
            str(self.db_path),
            GENERIC_READ | GENERIC_WRITE,
            0,  # share mode 0: exclusive probe
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL | FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if handle != INVALID_HANDLE_VALUE:
            _kernel32.CloseHandle(handle)
            return
        error = ctypes.get_last_error()
        if error in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION, 5):
            raise LocalDatabaseStateError(
                "LOCAL_DB_OCCUPIED",
                "数据库被其他进程占用，冷升级前请先关闭旧实例",
            )
        # ERROR_FILE_NOT_FOUND = 2: no database yet, nothing to occupy.
        if error != 2:
            raise LocalDatabaseStateError(
                "LOCAL_DB_OCCUPIED",
                f"无法探测数据库占用状态 (错误 {error})",
            )

    def _check_backup_dir(self, raw_backup_dir: Path) -> None:
        """Refuse a reparse-point backup directory or any raw ancestor.

        Runs on the *raw* (unresolved) path before the directory is created or
        written to, so a ``migration-backups`` junction can never redirect the
        backup elsewhere.
        """
        for candidate in (raw_backup_dir, *raw_backup_dir.parents):
            if _is_reparse_point(candidate):
                raise LocalValidationError(
                    f"备份目录不得是重解析点或符号链接: {candidate}"
                )

    def _write_sqlite_backup(self, backup_path: Path) -> None:
        """Copy the live database with the SQLite backup API (WAL included)."""
        source = sqlite3.connect(str(self.db_path))
        try:
            destination = sqlite3.connect(str(backup_path))
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()

    def _verify_backup(self, backup_path: Path, source_revision: str) -> None:
        """Verify a freshly written backup: integrity, FK and unique revision.

        The backup handle is closed by the caller's flow before the SHA-256 is
        computed, and the revision must equal the source revision checked just
        before the backup.
        """
        connection = sqlite3.connect(str(backup_path))
        try:
            integrity = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]
            if integrity != "ok":
                raise LocalStorageError("备份完整性检查失败，已拒绝迁移")
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                raise LocalStorageError("备份外键检查失败，已拒绝迁移")
            if d1_digest.single_revision(connection) != source_revision:
                raise LocalStorageError("备份版本与源库不一致，已拒绝迁移")
        finally:
            connection.close()

    def backup_before_migration(self, source_revision: str) -> Path:
        """Create a consistent pre-upgrade SQLite backup (WAL included).

        Writes to ``data_dir/migration-backups/pre-D2-<UTC>-<random>.sqlite``
        with an exclusive create (never overwrites a same-second/colliding
        file), verifies the backup's ``integrity_check`` /
        ``foreign_key_check`` / unique revision against ``source_revision``,
        closes every backup handle, then computes the SHA-256 and writes a
        manifest with only version, UTC time and hash (also exclusive). Any
        failure raises ``LocalStorageError`` and refuses the migration; the
        original database is never touched and a generated backup is kept.
        """
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self._check_backup_dir(self._raw_data_dir / "migration-backups")
            backup_dir = self.data_dir / "migration-backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
        except LocalValidationError:
            raise
        except OSError as exc:
            raise LocalStorageError("无法创建备份目录，已拒绝迁移") from exc

        stamp = _backup_timestamp()
        token = _unique_token()
        backup_path = backup_dir / f"pre-D2-{stamp}-{token}.sqlite"
        manifest_path = backup_dir / f"pre-D2-{stamp}-{token}.manifest.json"

        _reserve_exclusive(backup_path)
        try:
            self._write_sqlite_backup(backup_path)
            self._verify_backup(backup_path, source_revision)
        except LocalStorageError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported as a storage refusal
            raise LocalStorageError("备份旧数据库失败，已拒绝迁移") from exc

        try:
            digest = hashlib.sha256(backup_path.read_bytes()).hexdigest()
        except OSError as exc:
            raise LocalStorageError("读取备份文件进行校验失败，已拒绝迁移") from exc
        manifest = {
            "version": source_revision,
            "utc": stamp,
            "sha256": digest,
        }
        try:
            _write_exclusive_bytes(
                manifest_path,
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        except LocalStorageError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported as a storage refusal
            raise LocalStorageError("写入备份清单失败，已拒绝迁移") from exc
        return backup_path

    def _build_upgrade_guard(
        self, backup_path: Path, source_revision: str
    ) -> D1UpgradeGuard:
        """Capture the pre-upgrade schema/digest from the verified backup.

        Any OS/SQLite failure while reading the backup is mapped to a safe
        ``LocalStorageError`` (the original cause is kept, never SQL or rows).
        """
        try:
            connection = sqlite3.connect(str(backup_path))
        except sqlite3.Error as exc:
            raise LocalStorageError("无法打开备份数据库进行校验") from exc
        try:
            schema = d1_digest.capture_schema(connection)
            expected = d1_digest.digest(connection, schema)
        except LocalStorageError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported as a storage refusal
            raise LocalStorageError("备份数据库结构无法摘要") from exc
        finally:
            connection.close()
        return D1UpgradeGuard(source_revision, schema, expected)

    def _verify_committed_upgrade(
        self, guard: D1UpgradeGuard, config
    ) -> None:
        """Post-COMMIT read-back: head, integrity/FK and the same D1 digest.

        A failure refuses startup. The already committed database and the
        backup are preserved: nothing is rolled back, restored or stamped.
        Any OS/SQLite failure here is mapped to a safe ``LocalStorageError``
        (original cause kept, no SQL or business content exposed).
        """
        try:
            connection = sqlite3.connect(str(self.db_path))
        except sqlite3.Error as exc:
            raise LocalStorageError("升级后数据库校验无法打开") from exc
        try:
            integrity = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]
            if integrity != "ok":
                raise LocalStorageError("升级后数据库完整性检查失败")
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                raise LocalStorageError("升级后数据库外键检查失败")
            if d1_digest.single_revision(connection) != head_revision(config):
                raise LocalStorageError("升级后数据库版本异常")
            if (
                d1_digest.digest(connection, guard.schema)
                != guard.expected_digest
            ):
                raise LocalStorageError("升级后旧 D1 数据摘要不一致")
        except LocalStorageError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported as a storage refusal
            raise LocalStorageError("升级后数据库校验失败") from exc
        finally:
            connection.close()

    # ------------------------------------------------------------------
    # Prepare / dispose
    # ------------------------------------------------------------------

    def _upgrade_protection_relative_paths(
        self, operation_dir: Path | None
    ) -> tuple[str, str]:
        op_name: str | None = None
        if operation_dir is not None:
            try:
                candidate = Path(operation_dir)
                if (
                    candidate.parent.name == "migration-backups"
                    and len(candidate.name) == 32
                    and all(ch in "0123456789abcdef" for ch in candidate.name)
                ):
                    op_name = candidate.name
            except Exception:  # noqa: BLE001 - display context fallback
                op_name = None
        if op_name is not None:
            rel = f"migration-backups/{op_name}"
            return rel, f"{rel}/pre-upgrade.kgmbackup"
        return "migration-backups", "migration-backups/<操作号>/pre-upgrade.kgmbackup"

    def _confirm_host_upgrade_metadata(self, resolution: Any) -> None:
        """Validate the host-provided protection metadata under the root lock.

        Only called for inspection.state == "upgrade" when a real old-head
        upgrade will start or resume.  Callers with no host metadata provider
        keep the historical runtime behavior; a host provider must supply a
        confirmable app_version/source_identity and its exceptions are treated
        as unconfirmed (original exception preserved with host context).
        """
        provider = getattr(self, "upgrade_protection_metadata", None)
        if provider is None:
            return
        op_rel, pkg_rel = self._upgrade_protection_relative_paths(
            getattr(resolution, "operation_dir", None)
        )
        phase = None
        resolution_state = getattr(resolution, "state", None)
        if isinstance(resolution_state, Mapping):
            candidate_phase = resolution_state.get("phase")
            if isinstance(candidate_phase, str) and candidate_phase:
                phase = candidate_phase
        context = {
            "kind": "identity_unavailable",
            "old_version_usable": False,
            "committed": False,
            "phase": phase,
            "operation_relative_path": op_rel,
            "package_relative_path": pkg_rel,
            "code": "UPGRADE_PROTECTION_IDENTITY_UNAVAILABLE",
        }
        try:
            metadata = provider() if callable(provider) else provider
        except BaseException as exc:
            inherited_code = getattr(exc, "code", None)
            if isinstance(inherited_code, str) and inherited_code:
                context["code"] = inherited_code
            self._host_upgrade_identity_unavailable = True
            self._host_upgrade_identity_context = context
            try:
                setattr(exc, "kgm_upgrade_host", context)
            except Exception:  # noqa: BLE001 - preserve original exception
                pass
            raise
        valid = False
        if isinstance(metadata, Mapping):
            version = metadata.get("app_version")
            source = metadata.get("source_identity")
            if (
                isinstance(version, str)
                and 1 <= len(version) <= 128
                and "\x00" not in version
                and isinstance(source, Mapping)
            ):
                try:
                    from app.local import upgrade_protection as _upgrade_prot

                    _upgrade_prot._normalise_source_identity(source)  # noqa: SLF001
                    valid = True
                except Exception:  # noqa: BLE001 - unconfirmed metadata
                    valid = False
        if not valid:
            error = LocalDatabaseStateError(
                "UPGRADE_PROTECTION_IDENTITY_UNAVAILABLE",
                "程序版本身份无法确认，已停止升级前保护",
            )
            try:
                setattr(error, "kgm_upgrade_host", context)
            except Exception:  # noqa: BLE001 - preserve original error
                pass
            self._host_upgrade_identity_unavailable = True
            self._host_upgrade_identity_context = context
            raise error
        # Cache the one host confirmation so the subsequent protection
        # manifest construction uses exactly the confirmed identity.
        try:
            self.upgrade_protection_metadata = dict(metadata)
        except Exception:  # noqa: BLE001 - metadata remains validated
            pass

    def prepare(self) -> DatabaseInspection:
        """Hold the OS-exclusive runtime lock for the full lifetime.

        Before any schema work: classify the database. For a known old
        revision (non-empty, not already head) probe occupation, back up
        with WAL data, verify revision/integrity/FK, then run the Alembic
        upgrade inside one explicit transaction, and finally re-check D1
        logical summary. Unknown revisions are refused without backup or
        migration. The lock is released only in ``dispose()`` or on a failed
        ``prepare()``.
        """
        if self.prepared:
            # Idempotent: return the already-ready inspection without touching
            # schema, migration, backup or the lock again.
            assert self._inspection is not None
            return self._inspection

        # Re-validate the raw managed paths before the first SQLite check:
        # they may have been replaced with a junction/hardlink alias after
        # construction.
        self.weekly_export_manager = None
        self._weekly_export_binding = None
        self.listening_export_manager = None
        self._check_managed_paths()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._acquire_lock()
        engine: Engine | None = None
        guard: D1UpgradeGuard | None = None
        upgrade_operation_dir: Path | None = None
        upgrade_committed = False
        upgrade_finalized = False
        initial_inspection = None
        self._host_upgrade_identity_unavailable = False
        self._host_upgrade_identity_context = None
        try:
            # The lock is verified through the handle just acquired, not a
            # second handle, so a second instance still reports
            # LOCAL_APP_ALREADY_RUNNING rather than a path error.
            self._validate_lock_handle()
            # Restore repair runs while the data-root lock is held, before any
            # schema migration, prompt sync, AI executor, HTTP or UI.  Read the
            # real restore journal/receipt first; if an upgrade operation is
            # also unresolved, prove the same active group before any restore
            # file move or journal cleanup.
            from app.local import (
                restore_recovery,
                upgrade_protection as upgrade_prot,
            )

            self.restore_continuity = None
            restore_preflight = restore_recovery.inspect_startup_restore(self)
            if restore_preflight is not None:
                upgrade_prot.preflight_restore_upgrade_same_group(
                    self, restore_preflight
                )
                journal = restore_preflight.get("journal")
                continuity = (
                    journal.get("continuity")
                    if isinstance(journal, dict)
                    else None
                )
                if isinstance(continuity, dict):
                    self.restore_continuity = dict(continuity)
                else:
                    receipt = restore_preflight.get("receipt")
                    continuity = (
                        receipt.get("continuity")
                        if isinstance(receipt, dict)
                        else None
                    )
                    if isinstance(continuity, dict):
                        self.restore_continuity = dict(continuity)
            self.restore_notice = restore_recovery.resolve_startup_restore(self)
            # Preserve the raw backup-directory junction refusal before any
            # upgrade state scan or write.
            self._check_backup_dir(self._raw_data_dir / "migration-backups")
            config = alembic_config(self.db_path)
            inspection = inspect_database(self.db_path, config)
            initial_inspection = inspection

            resolution = upgrade_prot.resolve_upgrade_protection(
                self, inspection, config
            )
            backup_path: Path | None = None

            if resolution.action == "verified_current":
                if inspection.state != "current":
                    raise LocalDatabaseStateError(
                        "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                        "升级保护已完成记录与实际数据库头不符；已暂停写入",
                    )
                upgrade_finalized = True
            elif inspection.state in ("empty", "current"):
                if resolution.action != "none":
                    raise LocalDatabaseStateError(
                        "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                        "升级保护状态与空库/当前库不符；已暂停写入和自动备份",
                    )
                # Nothing to upgrade: empty DB baselines by ensure path, or
                # already at head. No backup/summary is produced here.
            elif inspection.state == "upgrade":
                if not inspection.current_revision:
                    raise LocalDatabaseStateError(
                        "LOCAL_DB_MIGRATION_FAILED",
                        "升级前无法确认旧数据库版本",
                    )
                if resolution.action in (
                    "resume_protected",
                    "resume_migrating_old",
                    "none",
                    "intent_aborted",
                ):
                    # The real state classification already happened under the
                    # root lock after restore coordination.  Confirm the host's
                    # version metadata once whenever this old-head upgrade will
                    # start or resume.
                    self._confirm_host_upgrade_metadata(resolution)
                if resolution.action in (
                    "resume_protected",
                    "resume_migrating_old",
                ):
                    if (
                        resolution.operation_dir is None
                        or resolution.backup_path is None
                        or resolution.guard is None
                    ):
                        raise LocalDatabaseStateError(
                            "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                            "升级保护恢复上下文不完整；已暂停写入和自动备份",
                        )
                    upgrade_operation_dir = resolution.operation_dir
                    guard, backup_path = upgrade_prot.verify_and_mark_migrating(
                        upgrade_operation_dir,
                        self,
                        resolution.backup_path,
                        guard=resolution.guard,
                    )
                elif resolution.action in ("none", "intent_aborted"):
                    # Known non-empty old revision: path/space/permission
                    # preflight and durable intent precede the backup.
                    self.check_database_not_occupied()
                    operation = upgrade_prot.begin_upgrade_operation(
                        self, inspection.current_revision
                    )
                    upgrade_operation_dir = operation.operation_dir
                    backup_path = self.backup_before_migration(
                        inspection.current_revision
                    )
                    guard = self._build_upgrade_guard(
                        backup_path, inspection.current_revision
                    )
                    upgrade_prot.complete_upgrade_protection(
                        operation, self, backup_path, guard=guard
                    )
                    guard, backup_path = upgrade_prot.verify_and_mark_migrating(
                        operation, self, backup_path, guard=guard
                    )
                else:
                    raise LocalDatabaseStateError(
                        "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                        "升级保护状态与真实数据库状态不符；已暂停写入和自动备份",
                    )
            elif inspection.state in ("unknown_version",):
                raise LocalDatabaseStateError(
                    "LOCAL_DB_VERSION_UNSUPPORTED",
                    "数据库版本无法识别或来自更新的程序版本",
                )
            elif inspection.state in ("unmanaged", "unreadable"):
                raise LocalDatabaseStateError(
                    "LOCAL_DB_NOT_MANAGED",
                    "数据库文件包含无法识别的数据且没有本地版本记录",
                )

            if guard is None:
                inspection = ensure_local_schema(self.db_path)
            else:
                if upgrade_operation_dir is None:
                    raise LocalDatabaseStateError(
                        "LOCAL_UPGRADE_RECOVERY_REQUIRED",
                        "升级保护状态目录缺失；已暂停写入和自动备份",
                    )
                inspection = ensure_local_schema(
                    self.db_path, d1_guard=guard
                )
                upgrade_committed = True
                # COMMIT returned: persist committed_pending_verify before
                # post-COMMIT verification; verified is persisted and read
                # back before any engine or startup writes open.
                upgrade_prot.record_committed_pending(upgrade_operation_dir)
                upgrade_prot.verify_committed_and_mark_verified(
                    upgrade_operation_dir, self, guard, config
                )
                upgrade_finalized = True
            with self._continuity_commit_gate:
                _verify_continuity_state(self.db_path)
                engine = create_local_engine(self.db_path)
                self._session_factory = sessionmaker(
                    bind=engine,
                    autocommit=False,
                    autoflush=False,
                    expire_on_commit=False,
                )
                self._engine = engine
                self._inspection = inspection
                self._repair_calendar_2027_best_effort()
                self._invalidate_weekly_attempts()
                self._sync_prompt_bundles_best_effort()
                with self._continuity_condition:
                    self._engine_generation += 1
                    engine_token = object()
                    self._engine_generation_token = engine_token
                    self._continuity_pending_stage = None
                    self._continuity_candidate = (
                        self._recovered_continuity_candidate_locked(
                            engine_token
                        )
                    )
                    self._continuity_condition.notify_all()
                return inspection
        except BaseException as exc:
            # Preserve the original exception type/message/cause while carrying
            # truthful upgrade-maintenance context to the host UI.
            existing_context = getattr(exc, "kgm_upgrade_host", None)
            identity_context = (
                self._host_upgrade_identity_unavailable
                or (
                    isinstance(existing_context, dict)
                    and existing_context.get("kind") == "identity_unavailable"
                )
            )
            if (
                identity_context
                and not (
                    isinstance(existing_context, dict)
                    and existing_context.get("kind") == "identity_unavailable"
                )
                and isinstance(self._host_upgrade_identity_context, dict)
            ):
                try:
                    setattr(
                        exc,
                        "kgm_upgrade_host",
                        self._host_upgrade_identity_context,
                    )
                except Exception:  # noqa: BLE001 - preserve original exception
                    pass
            if not upgrade_finalized and not identity_context:
                try:
                    from app.local import upgrade_protection as _upgrade_prot

                    _upgrade_prot.attach_prepare_failure_context(
                        self,
                        exc,
                        committed=upgrade_committed,
                        operation_dir=upgrade_operation_dir,
                        inspection=initial_inspection,
                    )
                except Exception:  # noqa: BLE001 - never mask original failure
                    pass
            # A partially created engine must not stay half-prepared: close it,
            # clear every handle, and release only this runtime's own lock.
            if engine is not None:
                try:
                    engine.dispose()
                except Exception:  # noqa: BLE001 - never mask the original failure
                    pass
            self._engine = None
            self._session_factory = None
            self._inspection = None
            with self._continuity_commit_gate:
                with self._continuity_condition:
                    self._invalidate_continuity_locked()
            self._release_lock()
            raise

    def _repair_calendar_2027_best_effort(self) -> None:
        """Fill the official 2027 gap in existing data without blocking launch.

        The repair is a no-op for a registered test provider, an unavailable
        real library, other uncovered years, or an already repaired database.
        A failure is recorded and leaves the original data untouched (the
        repair runs in one transaction); normal reads and the version-specific
        "calendar data not ready" response keep working.
        """
        from app.local import calendar_repair

        self.calendar_repair_error = None
        try:
            calendar_repair.repair_current_calendars(self)
        except Exception as exc:  # noqa: BLE001 - repair must never block startup
            self.calendar_repair_error = getattr(
                exc, "code", "CALENDAR_REPAIR_UNAVAILABLE"
            )

    def _invalidate_weekly_attempts(self) -> None:
        """New launch: interrupted native attempts become indeterminate."""
        from app.local import weekly_plan_operations
        from app.local.tx import begin_immediate, rollback

        session = self.session()
        try:
            begin_immediate(session)
            try:
                weekly_plan_operations.invalidate_in_progress(session)
                session.commit()
            except BaseException:
                rollback(session)
                raise
        finally:
            session.close()

    def _rotate_weekly_tokens(self) -> None:
        from app.local import weekly_plan_tokens

        weekly_plan_tokens.rotate_key(self)

    def _sync_prompt_bundles_best_effort(self) -> None:
        """Register this build's prompt bundles without blocking the app.

        A failure (e.g. a same-key/different-hash package conflict, or a
        refused contract downgrade) is recorded and only disables the AI prompt
        endpoints; every manual read/edit/save/export path keeps working.
        """
        self.prompt_sync_error = None
        if self._session_factory is None:  # pragma: no cover - caller ensures
            return
        from app.local.errors import LocalError
        from app.local.prompt_bundles import sync_prompt_bundles

        session = self._session_factory()
        try:
            sync_prompt_bundles(session)
        except LocalError as exc:
            self.prompt_sync_error = exc.code
        except Exception:  # noqa: BLE001 - AI-only degradation, never a crash
            self.prompt_sync_error = "PROMPT_SYNC_UNAVAILABLE"
        finally:
            session.close()

    def session(self) -> Session:
        with self._session_lock:
            if self._session_factory is None:
                raise RuntimeError("LocalRuntime.prepare() has not been called")
            session = self._session_factory()
            self._live_sessions.add(session)
            return session

    def _retire_engine(self, engine: Engine | None) -> None:
        """Close live sessions and permanently invalidate one engine generation.

        ``Engine.dispose()`` alone is not enough: an already held Session can
        obtain a fresh connection afterwards and write to whatever path the
        old engine still names.  The pool creator is replaced *before* any
        DBAPI connect, so an old generation cannot even create an empty SQLite
        file during the move gap.  A failure to install that guard is fatal to
        the retirement, never silently ignored.
        """
        if engine is None:
            return
        pool = getattr(engine, "pool", None)
        if pool is None or not hasattr(pool, "_creator"):
            raise RuntimeError("cannot install retired engine connection guard")
        pool._creator = _refuse_retired_creator  # noqa: SLF001 - mandatory guard
        try:
            event.listen(engine, "connect", _refuse_retired_connection)
        except Exception as exc:  # noqa: BLE001 - creator guard is primary
            raise RuntimeError("cannot install retired engine connect guard") from exc
        with self._session_lock:
            sessions = list(self._live_sessions)
            self._live_sessions.clear()
        for session in sessions:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - retirement must not be masked
                pass
        engine.dispose()

    def _invalidate_continuity_locked(self) -> None:
        """Invalidate every staged/active continuity commit (caller holds lock)."""
        self._engine_generation += 1
        self._engine_generation_token = None
        self._continuity_pending_stage = None
        self._continuity_candidate = None
        self._continuity_condition.notify_all()

    def _recovered_continuity_candidate_locked(
        self, engine_token: object
    ) -> _ContinuityCommitCandidate | None:
        notice = self.restore_notice
        raw = self.restore_continuity
        if not isinstance(notice, dict) or notice.get("state") != "installed":
            return None
        if not isinstance(raw, dict):
            return None
        operation_id = raw.get("operation_id")
        if not isinstance(operation_id, str) or not operation_id:
            return None
        notice_operation = notice.get("operation_id")
        if (
            isinstance(notice_operation, str)
            and notice_operation
            and notice_operation != operation_id
        ):
            return None
        try:
            transition_key = _continuity_transition_key(raw)
        except (TypeError, ValueError):
            return None
        return _ContinuityCommitCandidate(
            operation_id=operation_id,
            transition_key=transition_key,
            capability=None,
            engine_token=engine_token,
            recovered=True,
        )

    def _continuity_candidate_matches_locked(
        self,
        candidate: _ContinuityCommitCandidate | None,
        operation_id: str,
        transition_key: str,
        capability: object | None,
        recovered: bool,
    ) -> bool:
        if (
            candidate is None
            or candidate is not self._continuity_candidate
            or self._engine is None
            or self._engine_generation_token is None
            or candidate.engine_token is not self._engine_generation_token
            or candidate.operation_id != operation_id
            or candidate.transition_key != transition_key
            or candidate.recovered is not recovered
        ):
            return False
        if recovered:
            return candidate.capability is None and capability is None
        return capability is not None and candidate.capability is capability

    def stage_restore_continuity(
        self, operation_id: str, transition: Any
    ) -> object:
        """Bind one installed restore operation to the next engine generation."""
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError("restore operation id invalid")
        transition_key = _continuity_transition_key(transition)
        with self._continuity_commit_gate:
            with self._continuity_condition:
                if self._engine is not None:
                    raise RuntimeError(
                        "runtime engine must be closed before staging continuity"
                    )
                self._engine_generation += 1
                self._engine_generation_token = None
                self._continuity_candidate = None
                capability = object()
                self._continuity_pending_stage = _ContinuityCommitCandidate(
                    operation_id=operation_id,
                    transition_key=transition_key,
                    capability=capability,
                    engine_token=None,
                    recovered=False,
                )
                self._continuity_condition.notify_all()
                return capability

    def discard_restore_continuity(self, capability: object | None) -> None:
        if capability is None:
            return
        with self._continuity_commit_gate:
            with self._continuity_condition:
                changed = False
                pending = self._continuity_pending_stage
                if pending is not None and pending.capability is capability:
                    self._continuity_pending_stage = None
                    changed = True
                candidate = self._continuity_candidate
                if candidate is not None and candidate.capability is capability:
                    self._continuity_candidate = None
                    changed = True
                if changed:
                    self._engine_generation += 1
                    self._engine_generation_token = None
                    self._continuity_condition.notify_all()

    def consume_restore_commit(
        self,
        operation_id: str,
        transition: Any,
        capability: object | None,
        *,
        recovered: bool,
        callback: Any,
    ) -> tuple[str, str | None]:
        """Serialize one commit callback against retirement/replacement and peers.

        Validation, callback reservation, callback execution and result
        recording are ordered so a retirement/replacement either wins before
        the callback (returning stale without side effects) or waits for the
        in-flight callback to finish.  Concurrent same-operation callers wait
        for the first result; only an explicit later call retries a failed
        first ledger write.
        """
        try:
            transition_key = _continuity_transition_key(transition)
        except (TypeError, ValueError):
            return "stale", "RESTORE_CONTINUITY_INVALID"
        ident = threading.get_ident()
        with self._continuity_condition:
            candidate = self._continuity_candidate
            if not self._continuity_candidate_matches_locked(
                candidate, operation_id, transition_key, capability, recovered
            ):
                return "stale", "RESTORE_RUNTIME_CHANGED"
            if candidate.state == "committed":
                return "committed", None
            if candidate.in_flight_thread is not None:
                if candidate.in_flight_thread == ident:
                    return "pending", "RESTORE_CONTINUITY_COMMIT_IN_PROGRESS"
                while (
                    self._continuity_candidate is candidate
                    and candidate.in_flight_thread is not None
                ):
                    self._continuity_condition.wait()
                if not self._continuity_candidate_matches_locked(
                    candidate, operation_id, transition_key, capability, recovered
                ):
                    return "stale", "RESTORE_RUNTIME_CHANGED"
                if candidate.state == "committed":
                    return "committed", None
                return (
                    "pending",
                    candidate.last_error
                    or "RESTORE_CONTINUITY_COMMIT_FAILED",
                )
            candidate.in_flight_thread = ident
        error_code: str | None = None
        raised: BaseException | None = None
        result: tuple[str, str | None]
        with self._continuity_commit_gate:
            with self._continuity_condition:
                if (
                    not self._continuity_candidate_matches_locked(
                        candidate,
                        operation_id,
                        transition_key,
                        capability,
                        recovered,
                    )
                    or candidate.in_flight_thread != ident
                ):
                    if candidate.in_flight_thread == ident:
                        candidate.in_flight_thread = None
                    self._continuity_condition.notify_all()
                    return "stale", "RESTORE_RUNTIME_CHANGED"
            try:
                if callback is not None:
                    callback()
            except Exception as exc:  # noqa: BLE001 - ledger boundary
                error_code = str(getattr(exc, "code", type(exc).__name__))[:64]
            except BaseException as exc:
                raised = exc
                error_code = str(getattr(exc, "code", type(exc).__name__))[:64]
            with self._continuity_condition:
                if (
                    self._continuity_candidate_matches_locked(
                        candidate,
                        operation_id,
                        transition_key,
                        capability,
                        recovered,
                    )
                    and candidate.in_flight_thread == ident
                ):
                    candidate.in_flight_thread = None
                    if error_code is None:
                        candidate.state = "committed"
                        candidate.last_error = None
                        result = ("committed", None)
                    else:
                        candidate.last_error = error_code
                        result = ("pending", error_code)
                    self._continuity_condition.notify_all()
                else:
                    if candidate.in_flight_thread == ident:
                        candidate.in_flight_thread = None
                    self._continuity_condition.notify_all()
                    result = ("stale", "RESTORE_RUNTIME_CHANGED")
        if raised is not None:
            raise raised
        return result

    def close_engine_keep_lock(self) -> None:
        """Retire the current engine while retaining the data-root lock.

        Used by B2 restore before the DB family is moved.  The runtime object
        and ``.app-runtime.lock`` handle stay alive; only the engine family is
        invalidated.  ``reopen_after_restore()`` creates the next generation.
        """
        with self._continuity_commit_gate:
            with self._continuity_condition:
                self._invalidate_continuity_locked()
            self._pause_weekly_exports_for_retire()
            self._retire_listening_exports()
            with self._session_lock:
                engine = self._engine
            if engine is None:
                return
            self._rotate_weekly_tokens()
            self._retire_engine(engine)
            with self._session_lock:
                self._engine = None
                self._session_factory = None
                self._inspection = None

    def reopen_after_restore(
        self, *, continuity_capability: object | None = None
    ) -> DatabaseInspection:
        """Create a new engine generation after a committed restore.

        The caller must still own the same runtime lock.  This is a normal
        local startup inspection on the installed database: no restore
        rollback authority remains, and prompt-bundle sync is the ordinary
        startup write.  A non-current schema is refused rather than silently
        migrated after a committed switch.

        When ``continuity_capability`` is supplied, only the exact staged
        restore token may promote continuity onto this generation.  A stale
        core therefore cannot steal a newer core's pending stage or open the
        engine ahead of it.
        """
        if not self._owns_lock:
            raise RuntimeError("runtime lock is not held by this instance")
        engine: Engine | None = None
        with self._continuity_commit_gate:
            if self._engine is not None:
                raise RuntimeError("runtime engine must be closed before reopen")
            if continuity_capability is not None:
                pending = self._continuity_pending_stage
                if (
                    pending is None
                    or pending.capability is not continuity_capability
                    or pending.recovered
                    or pending.engine_token is not None
                ):
                    raise RuntimeError("restore continuity capability is stale")
            try:
                self.weekly_export_manager = None
                self._weekly_export_binding = None
                self.listening_export_manager = None
                self._check_managed_paths()
                self.data_dir.mkdir(parents=True, exist_ok=True)
                config = alembic_config(self.db_path)
                inspection = inspect_database(self.db_path, config)
                if inspection.state != "current":
                    raise LocalDatabaseStateError(
                        "LOCAL_RESTORE_REOPEN_FAILED",
                        "恢复后的数据库缺失、为空或不是当前受管版本，拒绝打开",
                    )
                _verify_continuity_state(self.db_path)
                engine = create_local_engine(self.db_path)
                session_factory = sessionmaker(
                    bind=engine,
                    autocommit=False,
                    autoflush=False,
                    expire_on_commit=False,
                )
                self._session_factory = session_factory
                self._engine = engine
                self._inspection = inspection
                # A new executor must build a new launch identity; never inherit
                # the old generation's launch_id.
                self.launch_id = None
                self._rotate_weekly_tokens()
                self._repair_calendar_2027_best_effort()
                self._invalidate_weekly_attempts()
                self._sync_prompt_bundles_best_effort()
                hook = self.prompt_package_restore_hook
                if callable(hook):
                    try:
                        hook()
                    except Exception:  # noqa: BLE001 - package failure never blocks reopen
                        pass
                with self._continuity_condition:
                    self._engine_generation += 1
                    engine_token = object()
                    self._engine_generation_token = engine_token
                    pending = self._continuity_pending_stage
                    self._continuity_pending_stage = None
                    if (
                        continuity_capability is not None
                        and pending is not None
                        and pending.capability is continuity_capability
                        and not pending.recovered
                        and pending.engine_token is None
                    ):
                        pending.engine_token = engine_token
                        pending.state = "pending"
                        pending.in_flight_thread = None
                        pending.last_error = None
                        self._continuity_candidate = pending
                    else:
                        self._continuity_candidate = None
                    self._continuity_condition.notify_all()
                return inspection
            except BaseException:
                self._session_factory = None
                self._engine = None
                self._inspection = None
                if engine is not None:
                    self._retire_engine(engine)
                with self._continuity_condition:
                    self._invalidate_continuity_locked()
                raise

    def dispose(self) -> None:
        """Close the engine generation and release this runtime's own lock.

        Safe to call repeatedly and on an unprepared instance (which never owns
        the lock, so another holder is unaffected). The lock is released even
        when engine retirement raises, so the exclusive handle is never
        leaked; a real dispose error still propagates.
        """
        with self._continuity_commit_gate:
            with self._continuity_condition:
                self._invalidate_continuity_locked()
            self._pause_weekly_exports_for_retire()
            self._retire_listening_exports()
            with self._session_lock:
                engine = self._engine
                self._engine = None
                self._session_factory = None
                self._inspection = None
            self._rotate_weekly_tokens()
            try:
                self._retire_engine(engine)
            finally:
                if self._owns_lock:
                    self._release_lock()
