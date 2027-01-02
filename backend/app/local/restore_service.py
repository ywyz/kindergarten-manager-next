"""B2 restore core: preview, prepared group, switch, journal retirement.

The module is backend-only.  It never imports desktop, FastAPI, webview or UI
code; the host supplies only ``wait_host_idle`` and ``stop_transport`` through
``MaintenanceHooks``.  The core owns the maintenance lease and releases it only
after the active journal has been durably retired.
"""

from __future__ import annotations

import os
import secrets
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass, field
import re
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, runtime_checkable

from app.local import (
    ai_adoption,
    ai_task_service,
    backup_barrier,
    backup_fs,
    backup_validate,
    config_tokens,
    continuity,
    credentials,
    daily_plan_history_service,
    observation_ai_service,
    weekly_plan_tokens,
)
from app.local.backup_snapshot import (
    SnapshotContinuity,
    SnapshotService,
    VerifiedSnapshot,
)
from app.local.restore_fs import (
    RestorePathSet,
    cleanup_own_operation,
    copy_file,
    credential_overlap,
    directory_identity,
    ensure_private_dir,
    file_identity,
    operation_paths,
    path_is_within,
    probe_database_family,
    tree_manifest,
)
from app.local import restore_group, restore_journal
from app.local.restore_types import (
    CancelResult,
    InstallResult,
    MaintenanceHooks,
    PreparedDTO,
    PreviewDTO,
    RecoveryResult,
    ReopenResult,
    RestoreFailure,
    RestoreProgress,
)

_ASSET_PREFIX = "observations/assets/"
_RESOURCE_LIMIT = 64 * 1024 * 1024 * 1024
_AI_TIMEOUT = 60.0
_EXECUTOR_TIMEOUT = 10.0


@dataclass
class _PreviewRecord:
    dto: PreviewDTO
    package_path: Path
    verified: VerifiedSnapshot
    package_sha256: str
    # The verified package password, kept only for the duration of this
    # operation so the opted-in portable AI key can be re-sealed onto the
    # target machine after install.  It is never returned to any DTO or log and
    # is cleared when the preview is released.
    password: str | None = None


@dataclass
class _PreparedRecord:
    dto: PreparedDTO
    paths: RestorePathSet
    new_group: dict[str, Any]
    operation_identity: tuple[int, int]
    snapshot_id: str
    # Optional teacher-opted-in sealed AI section (ciphertext only) and the
    # verified package password, carried so install() can re-seal the provider
    # key under this machine's credential root.  Neither is ever returned.
    ai_portable: dict[str, Any] | None = None
    package_password: str | None = None
    package_bytes: int = 0
    source_revision: str = ""
    target_revision: str = ""
    source_continuity: SnapshotContinuity = SnapshotContinuity()
    target_continuity: SnapshotContinuity = SnapshotContinuity()
    source_identity: dict[str, Any] = field(default_factory=dict)


_OP_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class RestoreContinuityTransition:
    """Safe immutable facts for batch 05's device-side continuity ledger.

    The record deliberately has no mutable paths and does not live in either
    the backup package or the business database.  A ledger must still bind it
    to its own device / target / configuration generation and must never turn
    F/N or a package path alone into upload coverage.
    """

    operation_id: str
    snapshot_id: str
    package_sha256: str
    package_bytes: int
    source_revision: str
    target_revision: str
    source_continuity: SnapshotContinuity
    old_continuity: SnapshotContinuity
    target_continuity: SnapshotContinuity
    source_identity: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, str) or not _OP_ID_RE.fullmatch(
            self.operation_id
        ):
            raise ValueError("restore continuity operation invalid")
        if not isinstance(self.snapshot_id, str) or not _OP_ID_RE.fullmatch(
            self.snapshot_id
        ):
            raise ValueError("restore continuity snapshot invalid")
        if not isinstance(self.package_sha256, str) or not _HEX64_RE.fullmatch(
            self.package_sha256
        ):
            raise ValueError("restore continuity package digest invalid")
        if type(self.package_bytes) is not int or self.package_bytes <= 0:
            raise ValueError("restore continuity package size invalid")
        for value, label in (
            (self.source_revision, "source revision"),
            (self.target_revision, "target revision"),
        ):
            if (
                not isinstance(value, str)
                or not value
                or len(value) > 128
            ):
                raise ValueError(f"restore continuity {label} invalid")
        if not isinstance(self.source_continuity, SnapshotContinuity):
            raise ValueError("restore continuity source point invalid")
        if not isinstance(self.old_continuity, SnapshotContinuity):
            raise ValueError("restore continuity old point invalid")
        if not isinstance(self.target_continuity, SnapshotContinuity):
            raise ValueError("restore continuity target point invalid")
        identity = self.source_identity
        if not isinstance(identity, dict) or len(identity) > 32:
            raise ValueError("restore continuity source identity invalid")
        checked_identity: dict[str, Any] = {}
        for key, value in identity.items():
            if (
                not isinstance(key, str)
                or not key
                or len(key) > 64
                or not (
                    type(value) is bool
                    or type(value) is int
                    or (isinstance(value, str) and len(value) <= 256)
                )
            ):
                raise ValueError("restore continuity source identity invalid")
            checked_identity[key] = value
        object.__setattr__(self, "source_identity", checked_identity)

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "snapshot_id": self.snapshot_id,
            "package_sha256": self.package_sha256,
            "package_bytes": self.package_bytes,
            "source_revision": self.source_revision,
            "target_revision": self.target_revision,
            "source_continuity": self.source_continuity.as_dict(),
            "old_continuity": self.old_continuity.as_dict(),
            "target_continuity": self.target_continuity.as_dict(),
            "source_identity": dict(self.source_identity),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "RestoreContinuityTransition":
        if not isinstance(raw, dict):
            raise ValueError("restore continuity object invalid")
        required = {
            "operation_id",
            "snapshot_id",
            "package_sha256",
            "package_bytes",
            "source_revision",
            "target_revision",
            "source_continuity",
            "old_continuity",
            "target_continuity",
            "source_identity",
        }
        if set(raw) != required:
            raise ValueError("restore continuity keys invalid")
        return cls(
            operation_id=raw["operation_id"],
            snapshot_id=raw["snapshot_id"],
            package_sha256=raw["package_sha256"],
            package_bytes=raw["package_bytes"],
            source_revision=raw["source_revision"],
            target_revision=raw["target_revision"],
            source_continuity=SnapshotContinuity.from_dict(
                raw["source_continuity"]
            ),
            old_continuity=SnapshotContinuity.from_dict(raw["old_continuity"]),
            target_continuity=SnapshotContinuity.from_dict(
                raw["target_continuity"]
            ),
            source_identity=raw["source_identity"],
        )


@runtime_checkable
class ContinuitySwitchSink(Protocol):
    """Batch 05 device-ledger integration seam (outside package/business DB).

    ``restore_pending`` is durable before the first live rename and must
    quarantine old coverage without writing business data.  ``installed``
    and ``reopened`` are observations only.  ``committed`` is the sole point
    where the host may switch generation G and record a trusted adopted
    point after the host rebuild succeeded; it must not create upload
    coverage from F/N or a package path.  ``failed`` reconciles canceled,
    keep-old or rolled-back operations to the old facts; recovery-required
    and reopen_failed outcomes stay pending/quarantined.
    """

    def restore_pending(self, transition: RestoreContinuityTransition) -> None:
        ...

    def restore_installed(
        self, transition: RestoreContinuityTransition
    ) -> None:
        ...

    def restore_reopened(self, transition: RestoreContinuityTransition) -> None:
        ...

    def restore_committed(
        self, transition: RestoreContinuityTransition
    ) -> None:
        ...

    def restore_failed(
        self, transition: RestoreContinuityTransition, outcome: str
    ) -> None:
        ...


@dataclass(frozen=True)
class RestoreContinuityCommitResult:
    operation_id: str
    state: str
    error_code: str | None = None


def _utc_text() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")


def _remove_empty_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        side = db_path.with_name(db_path.name + suffix)
        try:
            if side.exists() and side.stat().st_size == 0:
                side.unlink()
        except OSError:
            pass


def _credential_state_from_connection(
    connection: sqlite3.Connection, credential_root: Path
) -> tuple[bool, bool]:
    """Return (configured, locally decryptable) for this archive's active AI row."""
    configured = False
    ready = False
    try:
        state = connection.execute(
            "SELECT profile_id, database_uuid, current_config_version "
            "FROM local_ai_state LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return configured, ready
    if state is not None and state["current_config_version"]:
        profile_id = str(state["profile_id"])
        database_uuid = str(state["database_uuid"])
        try:
            version = connection.execute(
                "SELECT credential_id, base_url, model "
                "FROM local_ai_config_versions WHERE profile_id = ? AND version = ?",
                (profile_id, int(state["current_config_version"])),
            ).fetchone()
        except sqlite3.Error:
            return configured, ready
        if version is not None and version["credential_id"]:
            configured = bool(version["base_url"] and version["model"])
            try:
                credential = connection.execute(
                    "SELECT key_id, nonce, ciphertext, state "
                    "FROM local_ai_credentials WHERE id = ? AND profile_id = ?",
                    (str(version["credential_id"]), profile_id),
                ).fetchone()
            except sqlite3.Error:
                return configured, ready
            if (
                credential is not None
                and credential["key_id"]
                and credential["state"] == "active"
                and credential["nonce"] is not None
                and credential["ciphertext"] is not None
            ):
                try:
                    store = credentials.CredentialStore(
                        credential_root, database_uuid
                    )
                    master = store.load_master_key(str(credential["key_id"]))
                    saved = credentials.SavedSecret(
                        key_id=str(credential["key_id"]),
                        nonce=bytes(credential["nonce"]),
                        ciphertext=bytes(credential["ciphertext"]),
                    )
                    store.decrypt_secret(
                        master, saved, profile_id, str(version["credential_id"])
                    )
                    ready = True
                except Exception:  # noqa: BLE001 - preview is advisory
                    ready = False
    return configured, ready


def _credential_state(
    db_path: Path, credential_root: Path
) -> tuple[bool, bool]:
    """Read the installed archive's credential state after the switch."""
    try:
        connection = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return False, False
    connection.row_factory = sqlite3.Row
    try:
        return _credential_state_from_connection(connection, credential_root)
    except sqlite3.Error:
        return False, False
    finally:
        connection.close()


def _read_preview_meta(db_path: Path, credential_root: Path) -> dict[str, Any]:
    connection = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        profile = connection.execute(
            "SELECT display_name FROM local_profile LIMIT 1"
        ).fetchone()
        class_row = connection.execute(
            "SELECT name FROM local_classes WHERE id = "
            "(SELECT current_class_id FROM local_settings LIMIT 1)"
        ).fetchone()
        term_rows = connection.execute(
            "SELECT name FROM local_terms ORDER BY start_date, name"
        ).fetchall()
        counts: dict[str, int] = {}
        for key, table in (
            ("daily_plans", "local_daily_plans"),
            ("observations", "local_observation_records"),
            ("assets", "local_observation_assets"),
            ("listening_records", "local_listening_records"),
            ("listening_assets", "local_listening_assets"),
        ):
            try:
                value = connection.execute(
                    f'SELECT COUNT(*) FROM "{table}"'
                ).fetchone()[0]
            except sqlite3.Error:
                value = 0
            counts[key] = int(value)
        configured, ready = _credential_state_from_connection(
            connection, credential_root
        )
        return {
            "profile_present": profile is not None,
            "profile_name": str(profile["display_name"]) if profile else None,
            "class_name": str(class_row["name"]) if class_row else None,
            "term_names": tuple(str(row["name"]) for row in term_rows),
            "counts": counts,
            "credential_configured": configured,
            "credential_ready": ready,
        }
    finally:
        connection.close()


def _apply_todo_sync_consent_reset(db_path: Path) -> int:
    """Neutralize restored Nextcloud linkage rows in the prepared copy.

    A restored profile must never talk to the origin (or any other)
    Nextcloud account by itself: the linkage is data, but the consent to use
    machine credentials is per-machine.  After install sync is disabled, the
    list binding cleared, and every link detached (local todos retained,
    nothing pushed); rows with malformed URLs/hrefs are deleted outright so
    a corrupt package can never send a task to another server.
    """
    connection = sqlite3.connect(backup_fs.extended(db_path))
    changed = 0
    try:
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "local_todo_sync_settings" in tables:
            cursor = connection.execute(
                "DELETE FROM local_todo_sync_settings "
                "WHERE TRIM(server_url) = '' "
                "OR server_url NOT LIKE 'https://%' "
                "OR length(server_url) > 2048"
            )
            changed += int(cursor.rowcount or 0)
            connection.execute(
                "UPDATE local_todo_sync_settings "
                "SET enabled = 0, list_href = NULL, list_name = NULL, "
                "setting_version = setting_version + 1, updated_at = ?",
                (_utc_text(),),
            )
        if "local_todo_sync_links" in tables:
            cursor = connection.execute(
                "DELETE FROM local_todo_sync_links "
                "WHERE TRIM(remote_href) = '' OR remote_href NOT LIKE '/%' "
                "OR length(remote_href) > 2048 "
                "OR INSTR(remote_href, '\\') > 0 "
                "OR INSTR(remote_href, '..') > 0"
            )
            changed += int(cursor.rowcount or 0)
            connection.execute(
                "UPDATE local_todo_sync_links SET remote_missing = 1, "
                "remote_etag = NULL"
            )
        if changed or "local_todo_sync_settings" in tables:
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            connection.commit()
        return changed
    finally:
        connection.close()


def _apply_auth_cleanup(db_path: Path) -> int:
    """Expire one-time observation restore previews in the prepared copy."""
    connection = sqlite3.connect(backup_fs.extended(db_path))
    try:
        exists = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='local_observation_restore_previews'"
        ).fetchone()
        if exists is None:
            return 0
        cursor = connection.execute(
            "UPDATE local_observation_restore_previews "
            "SET consumed_at = ? WHERE consumed_at IS NULL",
            (_utc_text(),),
        )
        count = int(cursor.rowcount or 0)
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.commit()
        return count
    finally:
        connection.close()


class RestoreCore:
    def __init__(
        self,
        runtime,
        *,
        app_version: str = "",
        source_identity: dict[str, Any] | None = None,
        fault_injector: Callable[[str], None] | None = None,
        weekly_export_manager: Any = None,
        continuity_sink: ContinuitySwitchSink | None = None,
    ):
        self.runtime = runtime
        self.app_version = str(app_version or "")
        self.source_identity = dict(source_identity or {})
        self._fault_injector = fault_injector
        self.weekly_export_manager = weekly_export_manager
        self._lock = threading.RLock()
        self._previews: dict[str, _PreviewRecord] = {}
        self._prepared: dict[str, _PreparedRecord] = {}
        self._completed: dict[str, tuple[str, InstallResult]] = {}
        self._states: dict[str, str] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._active_operation: str | None = None
        self._active_phase = "idle"
        self._first_live_change = False
        self._install_lock = threading.Lock()
        self.continuity_sink = continuity_sink
        if continuity_sink is not None:
            for method_name in (
                "restore_pending",
                "restore_installed",
                "restore_reopened",
                "restore_committed",
                "restore_failed",
            ):
                if not callable(getattr(continuity_sink, method_name, None)):
                    raise TypeError(
                        f"continuity_sink missing {method_name}"
                    )
        self._continuity_transitions: dict[
            str, RestoreContinuityTransition
        ] = {}
        self._continuity_capabilities: dict[str, object] = {}
        self._continuity_phases: dict[str, str] = {}
        self._continuity_errors: dict[str, str] = {}
        self._reopened_operation: str | None = None
        self._committed_operation: str | None = None

    # -- continuity lifecycle interface ---------------------------------
    def continuity_phase(self, operation_id: str) -> str | None:
        return self._continuity_phases.get(operation_id)

    def continuity_error(self, operation_id: str) -> str | None:
        return self._continuity_errors.get(operation_id)

    def continuity_transition(
        self, operation_id: str
    ) -> RestoreContinuityTransition | None:
        return self._continuity_transitions.get(operation_id)

    def startup_continuity_transition(
        self,
    ) -> RestoreContinuityTransition | None:
        raw = getattr(self.runtime, "restore_continuity", None)
        if raw is None:
            return None
        try:
            return RestoreContinuityTransition.from_dict(raw)
        except (TypeError, ValueError):
            return None

    def _supersede_reopened(self, operation_id: str) -> None:
        if (
            self._reopened_operation is not None
            and self._reopened_operation != operation_id
        ):
            self._reopened_operation = None

    def _continuity_event(
        self,
        method_name: str,
        transition: RestoreContinuityTransition,
        *extra: Any,
        critical: bool = False,
    ) -> bool:
        if self.continuity_sink is None:
            return True
        try:
            getattr(self.continuity_sink, method_name)(transition, *extra)
            return True
        except Exception as exc:  # noqa: BLE001 - ledger boundary
            code = str(getattr(exc, "code", type(exc).__name__))[:64]
            self._continuity_errors[transition.operation_id] = code
            if critical:
                raise RestoreFailure(
                    "RESTORE_CONTINUITY_PENDING_FAILED",
                    "protection",
                    "无法记录恢复接续状态，当前档案未更改",
                ) from exc
            return False

    def _consume_restore_commit(
        self,
        transition: RestoreContinuityTransition,
        *,
        capability: object | None,
        recovered: bool,
    ) -> tuple[str, str | None]:
        operation_id = transition.operation_id
        consume = getattr(self.runtime, "consume_restore_commit", None)
        if not callable(consume):
            # Compatibility for a non-LocalRuntime test double: keep the
            # single-core seam without inventing a runtime generation.
            with self._lock:
                if self._committed_operation == operation_id:
                    return "committed", None
            ok = self._continuity_event("restore_committed", transition)
            return (
                ("committed", None)
                if ok
                else (
                    "pending",
                    self._continuity_errors.get(
                        operation_id,
                        "RESTORE_CONTINUITY_COMMIT_FAILED",
                    ),
                )
            )

        def callback() -> None:
            if self.continuity_sink is not None:
                self.continuity_sink.restore_committed(transition)

        return consume(
            operation_id,
            transition,
            capability,
            recovered=recovered,
            callback=callback,
        )

    def confirm_recovered_host_rebuilt(
        self, operation_id: str
    ) -> RestoreContinuityCommitResult:
        """Commit a crash-recovered installed restore after host rebuild.

        Runtime generation/operation identity is authoritative across all
        RestoreCore instances and engine retire/reopen cycles.  Concurrent
        same-operation calls share one commit side effect; a failed first
        ledger write stays pending for an explicit retry.
        """
        transition = self.startup_continuity_transition()
        if transition is None or transition.operation_id != operation_id:
            return RestoreContinuityCommitResult(
                operation_id,
                "stale",
                "RESTORE_RECOVERY_TRANSITION_UNAVAILABLE",
            )
        notice = getattr(self.runtime, "restore_notice", None)
        state = (
            str(notice.get("state") or "")
            if isinstance(notice, dict)
            else ""
        )
        if state != "installed":
            return RestoreContinuityCommitResult(
                operation_id,
                "stale",
                "RESTORE_RECOVERY_NOT_INSTALLED",
            )
        if not bool(getattr(self.runtime, "prepared", False)):
            return RestoreContinuityCommitResult(
                operation_id, "stale", "RESTORE_NOT_REOPENED"
            )
        try:
            actual = SnapshotContinuity.from_dict(
                backup_validate.inspect_continuity_state(
                    Path(self.runtime.db_path)
                )
            )
        except (TypeError, ValueError):
            return RestoreContinuityCommitResult(
                operation_id,
                "stale",
                "RESTORE_CONTINUITY_INVALID",
            )
        if actual != transition.target_continuity:
            return RestoreContinuityCommitResult(
                operation_id,
                "stale",
                "RESTORE_CONTINUITY_INVALID",
            )
        with self._lock:
            self._continuity_transitions[operation_id] = transition
            self._continuity_capabilities.pop(operation_id, None)
        result_state, error = self._consume_restore_commit(
            transition, capability=None, recovered=True
        )
        if result_state == "committed":
            with self._lock:
                self._committed_operation = operation_id
                self._reopened_operation = None
                self._continuity_phases[operation_id] = "committed_recovered"
            return RestoreContinuityCommitResult(operation_id, "committed")
        if result_state == "pending":
            code = error or "RESTORE_CONTINUITY_COMMIT_FAILED"
            with self._lock:
                if code != "RESTORE_CONTINUITY_COMMIT_IN_PROGRESS":
                    self._continuity_errors[operation_id] = code
                self._continuity_phases[operation_id] = (
                    "recovered_pending_ledger"
                )
            return RestoreContinuityCommitResult(
                operation_id,
                "pending",
                "RESTORE_CONTINUITY_COMMIT_FAILED",
            )
        with self._lock:
            if self._committed_operation == operation_id:
                self._committed_operation = None
            if self._reopened_operation == operation_id:
                self._reopened_operation = None
            self._continuity_phases[operation_id] = "stale"
        return RestoreContinuityCommitResult(
            operation_id, "stale", error or "RESTORE_RUNTIME_CHANGED"
        )

    def confirm_host_rebuilt(
        self, operation_id: str
    ) -> RestoreContinuityCommitResult:
        """Commit generation/adoption only after core reopen and host rebuild."""
        with self._lock:
            transition = self._continuity_transitions.get(operation_id)
            if transition is None:
                return RestoreContinuityCommitResult(
                    operation_id, "stale", "RESTORE_OPERATION_UNKNOWN"
                )
            capability = self._continuity_capabilities.get(operation_id)
            if capability is None:
                return RestoreContinuityCommitResult(
                    operation_id, "stale", "RESTORE_NOT_REOPENED"
                )
            phase = self._continuity_phases.get(operation_id)
            if not (
                (
                    self._reopened_operation == operation_id
                    and phase
                    in (
                        "reopened",
                        "reopened_pending_ledger",
                        "committed",
                    )
                )
                or (
                    self._committed_operation == operation_id
                    and phase == "committed"
                )
            ):
                return RestoreContinuityCommitResult(
                    operation_id, "stale", "RESTORE_NOT_REOPENED"
                )
        result_state, error = self._consume_restore_commit(
            transition, capability=capability, recovered=False
        )
        if result_state == "committed":
            with self._lock:
                self._committed_operation = operation_id
                self._reopened_operation = None
                self._continuity_phases[operation_id] = "committed"
            return RestoreContinuityCommitResult(operation_id, "committed")
        if result_state == "pending":
            code = error or "RESTORE_CONTINUITY_COMMIT_FAILED"
            with self._lock:
                if code != "RESTORE_CONTINUITY_COMMIT_IN_PROGRESS":
                    self._continuity_errors[operation_id] = code
                self._continuity_phases[operation_id] = (
                    "reopened_pending_ledger"
                )
            return RestoreContinuityCommitResult(
                operation_id,
                "pending",
                "RESTORE_CONTINUITY_COMMIT_FAILED",
            )
        with self._lock:
            if self._reopened_operation == operation_id:
                self._reopened_operation = None
            if self._committed_operation == operation_id:
                self._committed_operation = None
            self._continuity_phases[operation_id] = "stale"
        return RestoreContinuityCommitResult(
            operation_id, "stale", error or "RESTORE_RUNTIME_CHANGED"
        )

    # -- helpers ---------------------------------------------------------
    def _service(self) -> SnapshotService:
        return SnapshotService(
            self.runtime,
            app_version=self.app_version,
            source_identity=self.source_identity,
            executor=getattr(self.runtime, "ai_executor", None),
        )

    def _snap_progress(
        self, callback: Callable[[RestoreProgress], None] | None
    ):
        if callback is None:
            return None

        def emit(value) -> None:
            self._progress(
                callback,
                str(getattr(value, "stage", "")),
                int(getattr(value, "done", 0) or 0),
                int(getattr(value, "total", 0) or 0),
                getattr(value, "message", None),
            )

        return emit

    @staticmethod
    def _progress(
        callback: Callable[[RestoreProgress], None] | None,
        stage: str,
        done: int = 0,
        total: int = 0,
        message_key: str | None = None,
    ) -> None:
        if callback is None:
            return
        try:
            callback(RestoreProgress(stage, done, total, message_key))
        except Exception:  # noqa: BLE001 - progress must not change state
            pass

    @staticmethod
    def _check_cancel(cancel: threading.Event) -> None:
        if cancel.is_set():
            raise RestoreFailure("RESTORE_CANCELED", "cancel", "恢复已取消")

    def _fault(self, stage: str) -> None:
        """Test-only controlled stop seam; production leaves it None."""
        if self._fault_injector is not None:
            self._fault_injector(stage)

    @staticmethod
    def _map_backup_error(exc: BaseException) -> RestoreFailure:
        code = getattr(exc, "code", "")
        if code == "BACKUP_CANCELLED":
            return RestoreFailure("RESTORE_CANCELED", "verify", "恢复已取消")
        if code == "BACKUP_PASSWORD_REQUIRED":
            return RestoreFailure(
                "RESTORE_PASSWORD_REQUIRED", "verify", "加密备份需要密码"
            )
        if code == "BACKUP_AUTH_FAILED":
            return RestoreFailure(
                "WRONG_PASSWORD",
                "verify",
                "密码不正确或备份认证失败",
                retryable=True,
                details={"restore_code": "RESTORE_PASSWORD_INVALID"},
            )
        if code in (
            "BACKUP_MAGIC_INVALID",
            "BACKUP_FORMAT_UNSUPPORTED",
            "BACKUP_MODE_INVALID",
            "BACKUP_HEADER_INVALID",
            "BACKUP_HEADER_DIGEST",
            "BACKUP_KDF_INVALID",
            "BACKUP_SIZE_INVALID",
            "BACKUP_TRUNCATED",
            "BACKUP_PAYLOAD_INVALID",
            "BACKUP_MANIFEST_INVALID",
            "BACKUP_DB_REVISION_UNSUPPORTED",
            "BACKUP_DB_SCHEMA_UNTRUSTED",
            "BACKUP_DB_INTEGRITY",
            "BACKUP_DB_FOREIGN_KEY",
            "BACKUP_DB_LOGICAL_INVALID",
            "BACKUP_DB_RESOURCE_DUPLICATE",
            "BACKUP_RESOURCE_HASH",
            "BACKUP_RESOURCE_SIZE",
            "BACKUP_RESOURCE_IMAGE_INVALID",
            "BACKUP_PATH_INVALID",
        ):
            return RestoreFailure(
                "RESTORE_PACKAGE_INVALID",
                "verify",
                "备份文件无效或不受支持",
                details={"backup_code": str(code)},
            )
        if code in ("BACKUP_DB_MIGRATION_FAILED",):
            return RestoreFailure(
                "RESTORE_PACKAGE_INVALID",
                "verify",
                "旧版备份迁移失败",
                details={"backup_code": str(code)},
            )
        return RestoreFailure(
            "RESTORE_PACKAGE_INVALID", "verify", "备份文件无法校验"
        )

    def _wait_ai_terminal(self, cancel: threading.Event) -> None:
        deadline = time.monotonic() + _AI_TIMEOUT
        executor = getattr(self.runtime, "ai_executor", None)
        while True:
            self._check_cancel(cancel)
            session = self.runtime.session()
            try:
                snapshot = ai_task_service.active_task_snapshot(session)
            finally:
                session.close()
            if int(snapshot.get("live") or 0) == 0:
                return
            if executor is None or not executor.is_runnable():
                raise RestoreFailure(
                    "RESTORE_AI_ACTIVE", "quiesce", "仍有 AI 任务且执行器不可用"
                )
            if time.monotonic() >= deadline:
                raise RestoreFailure(
                    "RESTORE_AI_ACTIVE", "quiesce", "等待 AI 任务完成超时"
                )
            time.sleep(0.05)

    def _wait_executor_idle(self, owner: str, cancel: threading.Event) -> None:
        executor = getattr(self.runtime, "ai_executor", None)
        if executor is None:
            return
        executor.freeze(owner=owner)
        deadline = time.monotonic() + _EXECUTOR_TIMEOUT
        while time.monotonic() < deadline:
            self._check_cancel(cancel)
            if executor.is_snapshot_idle():
                return
            time.sleep(0.05)
        raise RestoreFailure(
            "RESTORE_AI_ACTIVE", "quiesce", "AI 执行器仍有活动或待持久化结果"
        )

    def _reset_authorizations(self) -> None:
        config_tokens.rotate_key()
        weekly_plan_tokens.rotate_key(self.runtime)
        try:
            from app.local import weekly_ai_adoption
        except ImportError:  # pragma: no cover - A module is optional only pre-G1
            weekly_ai_adoption = None
        for module in (
            ai_adoption,
            daily_plan_history_service,
            observation_ai_service,
            weekly_ai_adoption,
        ):
            reset = getattr(module, "reset_tokens", None) if module is not None else None
            if callable(reset):
                reset()

    # -- public API ------------------------------------------------------
    def preview(
        self,
        package_path: str | Path,
        password: str | None,
        *,
        operation_id: str,
        cancel: threading.Event,
        progress: Callable[[RestoreProgress], None] | None = None,
    ) -> PreviewDTO:
        path = Path(os.path.abspath(str(package_path)))
        if path_is_within(path, Path(self.runtime.data_dir)) or path_is_within(
            path, Path(self.runtime.credential_root)
        ):
            raise RestoreFailure(
                "RESTORE_SOURCE_INSIDE_DATA",
                "verify",
                "备份文件不得位于数据根或凭据根内",
            )
        if password is not None and not isinstance(password, str):
            raise RestoreFailure(
                "RESTORE_PASSWORD_REQUIRED", "verify", "密码格式不合法"
            )
        with self._lock:
            self._supersede_reopened(operation_id)
            state = self._states.get(operation_id)
            if state in ("canceled", "failed", "failed_keep_old", "recovery_required"):
                raise RestoreFailure(
                    "RESTORE_OPERATION_CANCELED",
                    "verify",
                    "该恢复操作已结束，请重新选择备份",
                )
            existing = self._previews.get(operation_id)
            if existing is not None:
                if existing.package_path != path:
                    raise RestoreFailure(
                        "RESTORE_OPERATION_CONFLICT",
                        "verify",
                        "同一恢复操作使用了不同备份文件",
                    )
                return existing.dto
            if self._active_operation not in (None, operation_id):
                raise RestoreFailure(
                    "RESTORE_BUSY", "verify", "已有恢复操作正在进行"
                )
            self._states[operation_id] = "previewing"
            self._cancel_events[operation_id] = cancel
        service = self._service()
        verified = None
        try:
            before = file_identity(path)
            verified = service.verify(
                path,
                password=password,
                cancel=cancel,
                progress=self._snap_progress(progress),
            )
            after = file_identity(path)
            if not before.present or before != after:
                raise RestoreFailure(
                    "RESTORE_PREVIEW_STALE", "verify", "备份文件在校验期间发生变化"
                )
            package_sha = after.sha256
            self._check_cancel(cancel)
        except RestoreFailure as exc:
            if verified is not None:
                try:
                    service.discard_verified(verified)
                except Exception:  # noqa: BLE001
                    pass
            with self._lock:
                if cancel.is_set():
                    self._states[operation_id] = "canceled"
                elif exc.code == "WRONG_PASSWORD":
                    self._states[operation_id] = "preview"
                else:
                    self._states[operation_id] = "failed"
            raise
        except Exception as exc:  # noqa: BLE001 - controlled package refusal
            if verified is not None:
                try:
                    service.discard_verified(verified)
                except Exception:  # noqa: BLE001
                    pass
            mapped = self._map_backup_error(exc)
            with self._lock:
                if cancel.is_set():
                    self._states[operation_id] = "canceled"
                elif mapped.code == "WRONG_PASSWORD":
                    self._states[operation_id] = "preview"
                else:
                    self._states[operation_id] = "failed"
            raise mapped from exc
        meta = _read_preview_meta(
            verified.database_path, Path(self.runtime.credential_root)
        )
        manifest = verified.manifest
        counts = dict(manifest.get("counts") or {})
        counts.update(
            {
                "daily_plans": int(meta["counts"].get("daily_plans", 0)),
                "observations": int(meta["counts"].get("observations", 0)),
                "assets": int(meta["counts"].get("assets", 0)),
                "listening_records": int(
                    meta["counts"].get("listening_records", 0)
                ),
                "listening_assets": int(
                    meta["counts"].get("listening_assets", 0)
                ),
            }
        )
        warnings: list[str] = []
        if verified.source_revision != verified.target_revision:
            warnings.append("legacy_schema_migrated")
        if not meta["profile_present"]:
            warnings.append("empty_profile")
        # A package that carries the opted-in portable section will have its
        # key re-sealed after the switch; it is not a \"re-enter it\" legacy
        # package.  Only a package without that section is honestly reported.
        credential_portable = isinstance(manifest.get("ai_portable"), dict)
        if (
            meta["credential_configured"]
            and not meta["credential_ready"]
            and not credential_portable
        ):
            warnings.append("credential_unavailable")
        if credential_portable and not password:
            warnings.append("ai_key_needs_password")
        dto = PreviewDTO(
            operation_id=operation_id,
            preview_id=secrets.token_urlsafe(24),
            package_name=path.name,
            package_bytes=int(path.stat().st_size),
            package_sha256=package_sha,
            snapshot_id=str(manifest["snapshot_id"]),
            created_at=str(manifest["created_at"]),
            app_version=str(manifest["app_version"]),
            source_revision=verified.source_revision,
            target_revision=verified.target_revision,
            counts=counts,
            profile_present=bool(meta["profile_present"]),
            profile_name=meta["profile_name"],
            class_name=meta["class_name"],
            term_names=tuple(meta["term_names"]),
            credential_configured=bool(meta["credential_configured"]),
            credential_ready=bool(meta["credential_ready"]),
            credential_portable=credential_portable,
            warnings=tuple(warnings),
        )
        with self._lock:
            self._previews[operation_id] = _PreviewRecord(
                dto=dto,
                package_path=path,
                verified=verified,
                package_sha256=package_sha,
                password=password,
            )
            self._states[operation_id] = "preview"
        return dto

    def prepare(
        self,
        preview: PreviewDTO,
        *,
        cancel: threading.Event,
        progress: Callable[[RestoreProgress], None] | None = None,
    ) -> PreparedDTO:
        canceled_record = None
        with self._lock:
            state = self._states.get(preview.operation_id)
            if state in ("canceled", "failed", "failed_keep_old", "recovery_required"):
                raise RestoreFailure(
                    "RESTORE_OPERATION_CANCELED",
                    "prepare",
                    "该恢复操作已结束，请重新选择备份",
                )
            if state == "preparing":
                raise RestoreFailure(
                    "RESTORE_BUSY", "prepare", "恢复准备已在进行"
                )
            existing = self._prepared.get(preview.operation_id)
            if existing is not None:
                return existing.dto
            record = self._previews.get(preview.operation_id)
            if record is None or record.dto.preview_id != preview.preview_id:
                raise RestoreFailure(
                    "RESTORE_PREVIEW_EXPIRED", "prepare", "恢复预览已失效"
                )
            if self._active_operation not in (None, preview.operation_id):
                raise RestoreFailure(
                    "RESTORE_BUSY", "prepare", "已有恢复操作正在进行"
                )
            stored_cancel = self._cancel_events.get(preview.operation_id)
            if cancel.is_set() or (stored_cancel is not None and stored_cancel.is_set()):
                self._states[preview.operation_id] = "canceled"
                self._previews.pop(preview.operation_id, None)
                canceled_record = record
            else:
                self._states[preview.operation_id] = "preparing"
        if canceled_record is not None:
            try:
                self._service().discard_verified(canceled_record.verified)
            except Exception:  # noqa: BLE001
                pass
            raise RestoreFailure("RESTORE_CANCELED", "prepare", "恢复已取消")
        record = self._previews.get(preview.operation_id)
        if record is None:  # pragma: no cover - lock/state race guard
            raise RestoreFailure(
                "RESTORE_PREVIEW_EXPIRED", "prepare", "恢复预览已失效"
            )
        try:
            current = file_identity(record.package_path)
        except RestoreFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RestoreFailure(
                "RESTORE_PACKAGE_MISSING", "prepare", "备份文件已不可读取"
            ) from exc
        if not current.present or current.sha256 != record.package_sha256:
            raise RestoreFailure(
                "RESTORE_PREVIEW_STALE", "prepare", "备份文件在预览后发生变化"
            )
        current_sha = current.sha256
        try:
            paths = operation_paths(
                self.runtime, preview.operation_id, create=True
            )
            operation_identity = directory_identity(paths.operation_dir)
        except BaseException:
            with self._lock:
                self._states[preview.operation_id] = (
                    "canceled" if cancel.is_set() else "failed"
                )
                self._previews.pop(preview.operation_id, None)
            try:
                self._service().discard_verified(record.verified)
            except Exception:  # noqa: BLE001
                pass
            raise
        created = False
        try:
            if paths.prepared_dir.joinpath("db", "kindergarten.db").exists():
                raise RestoreFailure(
                    "RESTORE_PREPARED_EXISTS",
                    "prepare",
                    "该恢复操作已有 prepared 组",
                )
            created = True
            ensure_private_dir(paths.prepared_dir / "db")
            ensure_private_dir(paths.prepared_dir / "assets")
            verified = record.verified
            db_bytes = int(verified.database_path.stat().st_size)
            resource_bytes = sum(
                int(item.get("bytes") or 0)
                for item in (verified.manifest.get("resources") or [])
            )
            required = db_bytes + resource_bytes + 32 * 1024 * 1024
            if shutil.disk_usage(paths.work_root).free < required:
                raise RestoreFailure(
                    "RESTORE_STORAGE_UNAVAILABLE",
                    "prepare",
                    "恢复工作区可用空间不足",
                )
            db_target = paths.prepared_dir / "db" / "kindergarten.db"
            self._progress(progress, "prepare", 0, 1, "copy_database")
            copied_db = copy_file(
                verified.database_path,
                db_target,
                expected_sha256=verified.target_sha256,
                cancel=cancel,
            )
            auth_count = _apply_auth_cleanup(db_target)
            _apply_todo_sync_consent_reset(db_target)
            # A snapshot-specific source declaration belongs only to the
            # package's isolated copy.  Never install it into the active
            # archive or carry its parent pointer into the next package.
            try:
                continuity.clear_snapshot_source_database(db_target)
            except continuity.ContinuityStateError as exc:
                raise RestoreFailure(
                    "RESTORE_CONTINUITY_INVALID",
                    "prepare",
                    "恢复准备副本无法隔离快照来源声明",
                ) from exc
            _remove_empty_sidecars(db_target)
            copied_db = file_identity(db_target)
            try:
                target_continuity = SnapshotContinuity.from_dict(
                    backup_validate.inspect_continuity_state(db_target)
                )
            except (TypeError, ValueError) as exc:
                raise RestoreFailure(
                    "RESTORE_CONTINUITY_INVALID",
                    "prepare",
                    "恢复准备副本的档案连续性状态无效",
                ) from exc
            if target_continuity != verified.target_continuity:
                raise RestoreFailure(
                    "RESTORE_CONTINUITY_INVALID",
                    "prepare",
                    "恢复准备副本的档案连续性状态与校验包不一致",
                )
            resources = list(verified.manifest.get("resources") or [])
            target_bytes = 0
            for index, entry in enumerate(resources, start=1):
                self._check_cancel(cancel)
                raw_path = str(entry["path"])
                if not raw_path.startswith(_ASSET_PREFIX):
                    raise RestoreFailure(
                        "RESTORE_ASSETS_UNSAFE", "prepare", "资源路径不在受管目录"
                    )
                relative = PurePosixPath(raw_path[len(_ASSET_PREFIX):])
                if relative.is_absolute() or ".." in relative.parts:
                    raise RestoreFailure(
                        "RESTORE_ASSETS_UNSAFE", "prepare", "资源路径越界"
                    )
                source = verified.resources_root.joinpath(*PurePosixPath(raw_path).parts)
                target = paths.prepared_dir / "assets" / Path(*relative.parts)
                copy_file(
                    source,
                    target,
                    expected_size=int(entry["bytes"]),
                    expected_sha256=str(entry["sha256"]),
                    cancel=cancel,
                )
                target_bytes += int(entry["bytes"])
                if index == 1 or index % 50 == 0:
                    self._progress(
                        progress,
                        "prepare",
                        index,
                        len(resources),
                        "copy_resources",
                    )
            if target_bytes > _RESOURCE_LIMIT:
                raise RestoreFailure(
                    "RESTORE_STORAGE_UNAVAILABLE", "prepare", "资源总量超过上限"
                )
            assets = tree_manifest(
                paths.prepared_dir / "assets", strict_regular=True
            )
            file_entries = [
                item for item in (assets.get("entries") or []) if item.get("kind") == "file"
            ]
            if len(file_entries) != len(resources):
                raise RestoreFailure(
                    "RESTORE_ASSETS_MISMATCH",
                    "prepare",
                    "prepared 资产数量与清单不一致",
                )
            new_group = {
                "db": copied_db.as_dict(),
                "assets": assets,
            }
            self._check_cancel(cancel)
            dto = PreparedDTO(
                operation_id=preview.operation_id,
                prepared_id=secrets.token_urlsafe(24),
                package_sha256=current_sha,
                db_sha256=copied_db.sha256,
                assets_manifest_hash=str(assets["digest"]),
                resource_count=len(resources),
                resource_bytes=target_bytes,
                auth_change_count=auth_count,
                profile_present=preview.profile_present,
            )
            with self._lock:
                self._prepared[preview.operation_id] = _PreparedRecord(
                    dto=dto,
                    paths=paths,
                    new_group=new_group,
                    operation_identity=operation_identity,
                    snapshot_id=str(record.verified.manifest.get("snapshot_id") or ""),
                    ai_portable=record.verified.manifest.get("ai_portable"),
                    package_password=record.password,
                    package_bytes=int(current.size),
                    source_revision=verified.source_revision,
                    target_revision=verified.target_revision,
                    source_continuity=verified.source_continuity,
                    target_continuity=target_continuity,
                    source_identity=dict(verified.manifest.get("source_identity") or {}),
                )
                self._states[preview.operation_id] = "prepared"
            return dto
        except BaseException:
            with self._lock:
                self._states[preview.operation_id] = (
                    "canceled" if cancel.is_set() else "failed"
                )
                self._previews.pop(preview.operation_id, None)
            if created:
                try:
                    cleanup_own_operation(paths, operation_identity)
                except Exception:  # noqa: BLE001 - preserve primary
                    pass
            raise
        finally:
            try:
                self._service().discard_verified(record.verified)
            except Exception:  # noqa: BLE001 - cleanup is reported by caller
                pass

    # -- install ---------------------------------------------------------
    def install(
        self,
        prepared: PreparedDTO,
        *,
        hooks: MaintenanceHooks,
        cancel: threading.Event,
        progress: Callable[[RestoreProgress], None] | None = None,
    ) -> InstallResult:
        with self._lock:
            done = self._completed.get(prepared.operation_id)
            if done is not None:
                if done[0] != prepared.prepared_id:
                    raise RestoreFailure(
                        "RESTORE_OPERATION_CONFLICT",
                        "install",
                        "同一恢复操作使用了不同 prepared 组",
                    )
                return done[1]
            record = self._prepared.get(prepared.operation_id)
            state = self._states.get(prepared.operation_id)
            if state in ("canceled", "failed", "failed_keep_old", "recovery_required"):
                raise RestoreFailure(
                    "RESTORE_OPERATION_CANCELED",
                    "install",
                    "该恢复操作已结束，请重新选择备份",
                )
            if record is None or record.dto.prepared_id != prepared.prepared_id:
                raise RestoreFailure(
                    "RESTORE_PREPARED_MISSING", "install", "恢复 prepared 组已失效"
                )
            if state == "installing":
                raise RestoreFailure(
                    "RESTORE_BUSY", "install", "恢复安装已在进行"
                )
            if self._active_operation not in (None, prepared.operation_id):
                raise RestoreFailure(
                    "RESTORE_BUSY", "install", "已有恢复操作正在进行"
                )
        if not self._install_lock.acquire(blocking=False):
            raise RestoreFailure(
                "RESTORE_BUSY", "install", "已有恢复操作正在进行"
            )
        operation_id = prepared.operation_id
        owner = f"restore:{operation_id}"
        if self.weekly_export_manager is not None:
            try:
                self.weekly_export_manager.pause(owner=owner)
            except BaseException:
                self._install_lock.release()
                raise
        paths = record.paths
        new_group = record.new_group
        journal: dict[str, Any] | None = None
        lease = None
        fenced = False
        engine_closed = False
        first_change = False
        terminal_done = False
        released = False
        guards: list[Any] = []
        warnings: list[str] = []
        failure: RestoreFailure | None = None
        continuity_transition: RestoreContinuityTransition | None = None
        continuity_capability: object | None = None
        continuity_pending = False
        continuity_outcome = "failed_keep_old"
        try:
            with self._lock:
                self._active_operation = operation_id
                self._active_phase = "install"
                self._first_live_change = False
                self._states[operation_id] = "installing"
                self._cancel_events[operation_id] = cancel
            if credential_overlap(self.runtime, paths):
                raise RestoreFailure(
                    "RESTORE_CREDENTIAL_OVERLAP",
                    "quiesce",
                    "凭据根与恢复组重叠，拒绝切换",
                )
            if any(
                [
                    not paths.protection_path.parent.is_dir(),
                    not paths.prepared_dir.is_dir(),
                ]
            ):
                raise RestoreFailure(
                    "RESTORE_PREPARED_MISSING", "install", "恢复工作目录缺失"
                )
            ensure_private_dir(paths.guard_dir)
            journal = restore_journal.new_journal(
                operation_id=operation_id,
                package={
                    "sha256": prepared.package_sha256,
                    "snapshot_id": record.snapshot_id,
                },
            )
            journal = restore_journal.write_journal(paths, journal)
            self._progress(progress, "install", 0, 1, "intent")
            barrier = backup_barrier.get_barrier(self.runtime.data_dir)
            lease = barrier.begin_intent(owner, cancel=cancel)
            barrier.wait_idle(lease, timeout=60.0, cancel=cancel)
            self._wait_ai_terminal(cancel)
            self._wait_executor_idle(owner, cancel)
            fenced = True
            barrier.acquire_exclusive(lease, cancel=cancel)
            barrier.validate_exclusive_lease(lease)
            # Final local-binding check belongs inside the exclusive barrier
            # and before any protection copy or live switch.  The host can
            # refuse a save/unsaved/target change that raced the long remote
            # confirmation recheck, without introducing another switch.
            verify_binding = getattr(hooks, "verify_install_binding", None)
            if callable(verify_binding):
                verify_binding(cancel)
            old_assets_manifest = tree_manifest(
                restore_group.live_assets_path(paths), strict_regular=False
            )
            old_bytes = sum(
                int(item.get("size") or 0)
                for item in old_assets_manifest.get("entries") or []
                if item.get("kind") == "file"
            )
            for name in restore_group.DB_COMPONENTS:
                candidate = restore_group.live_db_path(paths, name)
                if candidate.exists():
                    old_bytes += int(candidate.stat().st_size)
            if shutil.disk_usage(paths.guard_root).free < old_bytes + 32 * 1024 * 1024:
                raise RestoreFailure(
                    "RESTORE_STORAGE_UNAVAILABLE",
                    "protection",
                    "保护副本可用空间不足",
                )
            self._progress(progress, "protection", 0, 1, "protection")
            # The protection copy is captured from the *current* archive and
            # is the only thing standing between the teacher and an
            # unrecoverable switch.  A refusal here (for example a database
            # the validator does not accept) must surface as its own fixed,
            # actionable code: nothing live has changed yet, so the archive is
            # untouched and an ordinary retry is the next action.  Busy and
            # cancel are the core's own outcomes and keep their codes.
            try:
                protection = self._service().capture_maintenance_protection(
                    lease=lease,
                    output=paths.protection_path,
                    cancel=cancel,
                    progress=self._snap_progress(progress),
                )
                protection_verified = self._service().verify(
                    paths.protection_path,
                    password=None,
                    cancel=cancel,
                    progress=self._snap_progress(progress),
                )
                # The verify result is this operation's own temporary staging
                # copy of the *formal* protection package.  Copy the scalars
                # the journal needs, then release the staging by its verified
                # identity - before the protection_ready journal write and
                # long before the switch - so nothing of the teacher's old
                # archive stays parked in a verify-* directory.  The formal
                # package, prior protection packages and every other
                # operation's directories are never touched; a release
                # failure surfaces as RESTORE_PROTECTION_FAILED and refuses
                # the switch instead of being swallowed.
                protection_facts = {
                    "source_revision": protection_verified.source_revision,
                    "target_revision": protection_verified.target_revision,
                }
                self._service().discard_verified(protection_verified)
            except RestoreFailure:
                raise
            except (
                backup_barrier.SnapshotBusy,
                backup_barrier.SnapshotCancelled,
            ):
                raise
            except Exception as exc:  # noqa: BLE001 - controlled refusal
                raise RestoreFailure(
                    "RESTORE_PROTECTION_FAILED",
                    "protection",
                    "恢复前保护副本创建或核验材料释放失败，当前档案未更改；"
                    "请检查磁盘空间后重试",
                    details={
                        "backup_code": str(
                            getattr(exc, "code", "BACKUP_FAILED")
                        )
                    },
                ) from exc
            try:
                continuity_transition = RestoreContinuityTransition(
                    operation_id=operation_id,
                    snapshot_id=record.snapshot_id,
                    package_sha256=prepared.package_sha256,
                    package_bytes=record.package_bytes,
                    source_revision=record.source_revision,
                    target_revision=record.target_revision,
                    source_continuity=record.source_continuity,
                    old_continuity=protection.continuity,
                    target_continuity=record.target_continuity,
                    source_identity=record.source_identity,
                )
            except (TypeError, ValueError) as exc:
                raise RestoreFailure(
                    "RESTORE_CONTINUITY_INVALID",
                    "protection",
                    "恢复接续身份不合法，当前档案未更改",
                ) from exc
            journal = restore_journal.set_phase(
                paths,
                journal,
                "protection_ready",
                protection={
                    "path_name": paths.protection_path.name,
                    "sha256": protection.sha256,
                    "snapshot_id": protection.snapshot_id,
                    "source_revision": protection_facts["source_revision"],
                    "target_revision": protection_facts["target_revision"],
                },
                continuity=continuity_transition.as_dict(),
            )
            self._continuity_transitions[operation_id] = continuity_transition
            self._check_cancel(cancel)
            self._continuity_event(
                "restore_pending", continuity_transition, critical=True
            )
            continuity_pending = True
            self._continuity_phases[operation_id] = "pending"
            if not bool(hooks.wait_host_idle(cancel)):
                raise RestoreFailure(
                    "RESTORE_QUIESCE_FAILED", "quiesce", "宿主保存未能静止"
                )
            if not bool(hooks.stop_transport()):
                raise RestoreFailure(
                    "RESTORE_QUIESCE_FAILED", "quiesce", "本地服务未能确认停止"
                )
            executor = getattr(self.runtime, "ai_executor", None)
            if executor is not None and not bool(executor.dispose()):
                raise RestoreFailure(
                    "RESTORE_AI_ACTIVE", "quiesce", "AI 执行器未能确认退出"
                )
            self.runtime.close_engine_keep_lock()
            engine_closed = True
            if not probe_database_family(self.runtime.db_path):
                raise RestoreFailure(
                    "RESTORE_FILE_IN_USE", "quiesce", "数据库家族仍被占用"
                )
            assets_capture_guard = None
            data_capture_guard = backup_fs.DirectoryGuard(paths.data_dir)
            data_capture_guard.__enter__()
            if restore_group.live_assets_path(paths).exists():
                assets_capture_guard = backup_fs.DirectoryGuard(
                    restore_group.live_assets_path(paths)
                )
                assets_capture_guard.__enter__()
            try:
                old_group = restore_group.capture_old_group(paths)
            finally:
                if assets_capture_guard is not None:
                    assets_capture_guard.close()
                data_capture_guard.close()
            journal = restore_journal.set_phase(
                paths, journal, "quiesced", old=old_group, new=new_group
            )
            self._fault("after_quiesced")
            self._check_cancel(cancel)
            journal = restore_journal.set_phase(paths, journal, "switching")
            data_guard = backup_fs.DirectoryGuard(paths.data_dir)
            data_guard.__enter__()
            guards.append(data_guard)
            observations_dir = paths.data_dir / "observations"
            if not observations_dir.is_dir():
                observations_dir.mkdir(parents=True, exist_ok=True)
            observations_guard = backup_fs.DirectoryGuard(observations_dir)
            observations_guard.__enter__()
            guards.append(observations_guard)
            work_guard = backup_fs.DirectoryGuard(paths.work_root)
            work_guard.__enter__()
            guards.append(work_guard)
            old_guard = backup_fs.DirectoryGuard(paths.old_dir)
            old_guard.__enter__()
            guards.append(old_guard)
            prepared_guard = backup_fs.DirectoryGuard(paths.prepared_dir)
            prepared_guard.__enter__()
            guards.append(prepared_guard)
            self._progress(progress, "switch", 0, 1, "switch")
            for name in restore_group.DB_COMPONENTS:
                if not first_change:
                    self._check_cancel(cancel)
                source = restore_group.live_db_path(paths, name)
                if backup_fs.source_exists(source):
                    restore_group.move_live_component_to_old(paths, name)
                    if not first_change:
                        first_change = True
                        with self._lock:
                            self._first_live_change = True
                        if name == restore_group.DB_COMPONENTS[0]:
                            self._fault("after_old_db_main")
                        journal = restore_journal.set_phase(
                            paths,
                            journal,
                            "switching",
                            first_live_change_at=_utc_text(),
                        )
                    else:
                        if name == restore_group.DB_COMPONENTS[0]:
                            self._fault("after_old_db_main")
                        journal = restore_journal.write_journal(paths, journal)
                else:
                    journal = restore_journal.write_journal(paths, journal)
            if not first_change:
                self._check_cancel(cancel)
            restore_group.move_live_assets_to_old(paths)
            self._fault("after_old_assets")
            if not first_change:
                first_change = True
                with self._lock:
                    self._first_live_change = True
                journal = restore_journal.set_phase(
                    paths,
                    journal,
                    "switching",
                    first_live_change_at=_utc_text(),
                )
            journal = restore_journal.write_journal(paths, journal)
            if not first_change:
                self._check_cancel(cancel)
            restore_group.move_prepared_assets_to_live(paths)
            live_assets_guard = backup_fs.DirectoryGuard(
                restore_group.live_assets_path(paths)
            )
            live_assets_guard.__enter__()
            guards.append(live_assets_guard)
            self._fault("after_new_assets")
            if not first_change:
                first_change = True
                with self._lock:
                    self._first_live_change = True
                journal = restore_journal.set_phase(
                    paths,
                    journal,
                    "switching",
                    first_live_change_at=_utc_text(),
                )
            journal = restore_journal.write_journal(paths, journal)
            restore_group.move_prepared_db_to_live(paths)
            self._fault("after_new_db")
            journal = restore_journal.write_journal(paths, journal)
            self._progress(progress, "verify", 0, 1, "verify")
            schema_scratch = paths.operation_dir / "verify-schema"
            ensure_private_dir(schema_scratch)
            restore_group.verify_installed_group(
                paths, new_group, schema_scratch
            )
            journal = restore_journal.set_phase(
                paths, journal, "installed", new=new_group
            )
            self._fault("after_installed_journal")
            self._reset_authorizations()
            journal = restore_journal.terminal_journal(paths, journal)
            terminal_done = True
            self._fault("after_terminal_journal")
            # The restore group is now the authority; only after the terminal
            # journal may the optional portable AI key be re-sealed under this
            # machine's credential root.  A reseal problem never rolls back an
            # already-installed profile — it is reported as a warning so the
            # teacher can re-enter the key if needed.
            reseal = self._reseal_portable_ai(prepared.operation_id)
            if reseal is not None:
                warnings.append(reseal)
            elif record.ai_portable is None:
                # Legacy/non-opted-in package: if the restored archive has an
                # AI configuration whose local credential this machine cannot
                # open, say so at completion instead of only in the preview.
                configured, ready = _credential_state(
                    Path(self.runtime.db_path), Path(self.runtime.credential_root)
                )
                if configured and not ready:
                    warnings.append("credential_unavailable")
            try:
                restore_journal.write_receipt(paths, journal)
                restore_journal.archive_terminal(paths, journal)
            except Exception:  # noqa: BLE001 - terminal journal remains authority
                warnings.append("receipt_archive_pending")
            if continuity_transition is not None:
                stage_restore = getattr(
                    self.runtime, "stage_restore_continuity", None
                )
                if callable(stage_restore):
                    try:
                        continuity_capability = stage_restore(
                            operation_id, continuity_transition
                        )
                    except Exception:  # noqa: BLE001 - keep pending, never fake success
                        warnings.append("continuity_state_pending")
                    else:
                        self._continuity_capabilities[operation_id] = (
                            continuity_capability
                        )
                else:
                    warnings.append("continuity_state_pending")
            lease.release()
            released = True
            with self._lock:
                self._active_phase = "installed_retired"
                self._states[operation_id] = "installed_retired"
            if continuity_transition is not None:
                installed_notified = self._continuity_event(
                    "restore_installed", continuity_transition
                )
                self._continuity_phases[operation_id] = (
                    "installed_retired"
                    if installed_notified
                    else "installed_retired_pending_ledger"
                )
                if not installed_notified:
                    warnings.append("continuity_state_pending")
            self._progress(progress, "installed", 1, 1, "installed")
            result = InstallResult(
                operation_id=operation_id,
                state="installed_retired",
                protection_display_path=str(paths.protection_path),
                receipt_id=operation_id,
                old_group_preserved=True,
                lease_released=True,
                reopen_required=True,
                warnings=tuple(warnings),
            )
            with self._lock:
                self._completed[operation_id] = (prepared.prepared_id, result)
            return result
        except RestoreFailure as exc:
            failure = exc
        except backup_barrier.SnapshotCancelled:
            failure = RestoreFailure("RESTORE_CANCELED", "install", "恢复已取消")
        except backup_barrier.SnapshotBusy as exc:
            failure = RestoreFailure(
                "RESTORE_BUSY", "install", str(exc) or "恢复维护忙碌"
            )
        except Exception as exc:  # noqa: BLE001 - controlled storage failure
            failure = RestoreFailure(
                "RESTORE_SWITCH_FAILED",
                "switch",
                "恢复切换失败",
                details={"reason": type(exc).__name__},
            )
        finally:
            for guard in reversed(guards):
                try:
                    guard.close()
                except Exception:  # noqa: BLE001
                    pass
            failure_state = (
                "canceled"
                if failure is not None and failure.code == "RESTORE_CANCELED"
                else "failed_keep_old"
            )
            failure_receipt: str | None = None
            failure_reopen = False
            rollback_ok = False
            actual_changed = first_change
            if failure is not None:
                journal_old = (journal or {}).get("old") or {}
                journal_new = (journal or {}).get("new") or {}
                actual_changed = first_change
                if journal_old or journal_new:
                    try:
                        state = restore_group.live_group_state(
                            paths, journal_old, journal_new
                        )
                        actual_changed = actual_changed or bool(
                            state.get("changed")
                        )
                    except Exception:  # noqa: BLE001 - cannot prove untouched
                        actual_changed = True
                if actual_changed:
                    rollback_ok = False
                    try:
                        restore_group.rollback_to_old(paths, journal_new)
                        after = restore_group.live_group_state(
                            paths, journal_old, journal_new
                        )
                        rollback_ok = bool(
                            after.get("old_live")
                            and not after.get("new_live")
                        )
                    except Exception:  # noqa: BLE001
                        rollback_ok = False
                    if not rollback_ok:
                        if journal is not None:
                            try:
                                journal = restore_journal.set_phase(
                                    paths, journal, "recovery_required"
                                )
                            except Exception:  # noqa: BLE001
                                pass
                        # Keep the exclusive lease: the process must not write
                        # or open a normal engine over an incomplete group.
                        failure_state = "recovery_required"
                    else:
                        if journal is not None:
                            try:
                                journal = restore_journal.set_phase(
                                    paths, journal, "rolled_back"
                                )
                                terminal = restore_journal.terminal_journal(
                                    paths, journal
                                )
                                restore_journal.write_receipt(paths, terminal)
                                restore_journal.archive_terminal(paths, terminal)
                                failure_receipt = operation_id
                            except Exception:  # noqa: BLE001
                                # The rolled-back journal remains active and
                                # startup can verify it again.
                                pass
                        if lease is not None and not released:
                            lease.release()
                            released = True
                        if engine_closed:
                            try:
                                self.runtime.reopen_after_restore()
                            except Exception:  # noqa: BLE001
                                failure_reopen = True
                else:
                    if engine_closed:
                        if lease is not None and not released:
                            lease.release()
                            released = True
                        try:
                            self.runtime.reopen_after_restore()
                        except Exception:  # noqa: BLE001
                            failure_state = "recovery_required"
                    if failure_state != "recovery_required" and journal is not None:
                        try:
                            journal = restore_journal.set_phase(
                                paths,
                                journal,
                                "canceled"
                                if failure.code == "RESTORE_CANCELED"
                                else "failed_keep_old",
                            )
                            terminal = restore_journal.terminal_journal(
                                paths, journal
                            )
                            restore_journal.write_receipt(paths, terminal)
                            restore_journal.archive_terminal(paths, terminal)
                            failure_receipt = operation_id
                        except Exception:  # noqa: BLE001 - startup resolves
                            pass
                    if lease is not None and not released:
                        lease.release()
                        released = True
                executor = getattr(self.runtime, "ai_executor", None)
                if fenced and not engine_closed and executor is not None:
                    try:
                        executor.unfreeze(owner)
                    except Exception:  # noqa: BLE001
                        pass
                if failure_state != "recovery_required" and lease is not None and not released:
                    lease.release()
                    released = True
                with self._lock:
                    self._active_phase = failure_state
                    self._states[operation_id] = failure_state
                    self._active_operation = None
                if failure_state == "recovery_required":
                    continuity_outcome = "recovery_required"
                elif actual_changed and rollback_ok:
                    continuity_outcome = "rolled_back"
                elif failure.code == "RESTORE_CANCELED":
                    continuity_outcome = "canceled"
                else:
                    continuity_outcome = "failed_keep_old"
                if continuity_pending and continuity_transition is not None:
                    self._continuity_event(
                        "restore_failed",
                        continuity_transition,
                        continuity_outcome,
                    )
                    self._continuity_phases[operation_id] = (
                        f"failed:{continuity_outcome}"
                    )
                if continuity_capability is not None:
                    discard = getattr(
                        self.runtime, "discard_restore_continuity", None
                    )
                    if callable(discard):
                        try:
                            discard(continuity_capability)
                        except Exception:  # noqa: BLE001 - preserve failure
                            pass
                    self._continuity_capabilities.pop(operation_id, None)
                failure_result = InstallResult(
                    operation_id=operation_id,
                    state=failure_state,
                    protection_display_path=str(paths.protection_path)
                    if paths.protection_path.exists()
                    else "",
                    receipt_id=failure_receipt,
                    old_group_preserved=True,
                    lease_released=released,
                    reopen_required=failure_reopen,
                    warnings=tuple([failure.code]),
                )
                with self._lock:
                    self._completed[operation_id] = (
                        prepared.prepared_id,
                        failure_result,
                    )
                failure = failure_result  # type: ignore[assignment]
            elif not released and lease is not None:
                lease.release()
                released = True
            self._install_lock.release()
            if self.weekly_export_manager is not None:
                try:
                    self.weekly_export_manager.resume(owner=owner)
                except Exception:  # noqa: BLE001 - preserve primary
                    pass
        if isinstance(failure, InstallResult):
            return failure
        if failure is not None:
            state = "canceled" if failure.code == "RESTORE_CANCELED" else "failed_keep_old"
            result = InstallResult(
                operation_id=operation_id,
                state=state,
                protection_display_path=str(paths.protection_path)
                if paths.protection_path.exists()
                else "",
                receipt_id=None,
                old_group_preserved=True,
                lease_released=released,
                reopen_required=engine_closed and first_change,
                warnings=tuple([failure.code]),
            )
            with self._lock:
                self._completed[operation_id] = (prepared.prepared_id, result)
            return result
        raise AssertionError("install returned without result")

    def _reseal_portable_ai(self, operation_id: str) -> str | None:
        """Re-seal the optional portable AI key onto this machine after install.

        The package carried the provider key sealed under the *backup* password
        (never DPAPI).  Once the restored database is live, the active AI
        credential row points at a source-machine key this machine cannot open,
        so we decrypt with the backup password and write a fresh DPAPI master
        key + ciphertext under the *target* credential root.  Returns a warning
        key on refusal; never raises, since the profile is already installed.
        """
        record = self._prepared.get(operation_id)
        if record is None or record.ai_portable is None:
            return None
        if not record.package_password:
            return "ai_key_needs_password"
        db_path = Path(self.runtime.db_path)
        try:
            from app.local import ai_portable_backup

            connection = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
            try:
                row = connection.execute(
                    "SELECT s.profile_id, s.database_uuid "
                    "FROM local_ai_state s LIMIT 1"
                ).fetchone()
                profile_id = str(row[0]) if row is not None else None
                database_uuid = str(row[1]) if row is not None else None
            finally:
                connection.close()
            if not profile_id or not database_uuid:
                return "ai_key_no_target_profile"
            ai_portable_backup.restore_section(
                db_path=db_path,
                profile_id=profile_id,
                database_uuid=database_uuid,
                credential_root=Path(self.runtime.credential_root),
                section=record.ai_portable,
                password=record.package_password,
            )
        except Exception as exc:  # noqa: BLE001 - installed profile is final
            code = getattr(exc, "code", None)
            if code == "AI_PORTABLE_PASSWORD_INVALID":
                return "ai_key_password_mismatch"
            if code == "AI_PORTABLE_NO_TARGET":
                return "ai_key_no_target_profile"
            if code == "AI_PORTABLE_TARGET_MISMATCH":
                return "ai_key_target_mismatch"
            return "ai_key_reseal_failed"
        return None

    def reopen(self) -> ReopenResult:
        operation_id = self._active_operation or ""
        transition = self._continuity_transitions.get(operation_id)
        capability = self._continuity_capabilities.get(operation_id)
        try:
            if capability is not None:
                self.runtime.reopen_after_restore(
                    continuity_capability=capability
                )
            else:
                self.runtime.reopen_after_restore()
            if transition is not None:
                try:
                    actual_continuity = SnapshotContinuity.from_dict(
                        backup_validate.inspect_continuity_state(
                            Path(self.runtime.db_path)
                        )
                    )
                except (TypeError, ValueError) as exc:
                    raise RestoreFailure(
                        "RESTORE_CONTINUITY_INVALID",
                        "verify",
                        "重开后的档案连续性状态无效",
                    ) from exc
                if actual_continuity != transition.target_continuity:
                    raise RestoreFailure(
                        "RESTORE_CONTINUITY_INVALID",
                        "verify",
                        "重开后的档案连续性状态与恢复目标不一致",
                    )
            with self._lock:
                self._active_phase = "reopened"
                self._active_operation = None
                if transition is not None:
                    self._reopened_operation = operation_id
            notice = {
                "message_key": "restore.reopened",
                "prompt_sync_error": getattr(
                    self.runtime, "prompt_sync_error", None
                ),
            }
            if transition is not None:
                reopened_notified = self._continuity_event(
                    "restore_reopened", transition
                )
                self._continuity_phases[operation_id] = (
                    "reopened"
                    if reopened_notified
                    else "reopened_pending_ledger"
                )
                if not reopened_notified:
                    notice["continuity_state_pending"] = True
            return ReopenResult(
                operation_id=operation_id,
                state="reopened",
                prompt_sync_error=getattr(self.runtime, "prompt_sync_error", None),
                notice=notice,
            )
        except Exception as exc:  # noqa: BLE001 - data is already installed
            code = getattr(exc, "code", "RESTORE_REOPEN_FAILED")
            with self._lock:
                self._active_phase = "reopen_failed"
                self._reopened_operation = None
            if transition is not None:
                self._continuity_event(
                    "restore_failed", transition, "reopen_failed"
                )
                self._continuity_phases[operation_id] = "reopen_failed"
                discard = getattr(
                    self.runtime, "discard_restore_continuity", None
                )
                if callable(discard) and capability is not None:
                    try:
                        discard(capability)
                    except Exception:  # noqa: BLE001 - preserve original
                        pass
            return ReopenResult(
                operation_id=operation_id,
                state="reopen_failed",
                prompt_sync_error=getattr(self.runtime, "prompt_sync_error", None),
                notice={
                    "message_key": "restore.reopen_failed",
                    "code": str(code),
                },
                error_code=str(code),
            )

    def recover(self) -> RecoveryResult:
        from app.local.restore_recovery import resolve_startup_restore

        notice = resolve_startup_restore(self.runtime)
        if notice is None:
            notice = getattr(self.runtime, "restore_notice", None)
        return RecoveryResult(
            state=str((notice or {}).get("state", "none")),
            operation_id=(notice or {}).get("operation_id"),
            notice=notice,
            receipt_id=(notice or {}).get("receipt_id"),
        )

    def cancel(self, operation_id: str) -> CancelResult:
        discard = None
        cleanup = None
        with self._lock:
            state = self._states.get(operation_id)
            event = self._cancel_events.get(operation_id)
            if state in (
                "canceled",
                "failed",
                "failed_keep_old",
                "recovery_required",
                "installed_retired",
                "reopened",
            ) or operation_id in self._completed:
                return CancelResult(operation_id, state or "terminal", False)
            if event is None:
                return CancelResult(operation_id, "unknown", False)
            if state == "installing" or self._active_operation == operation_id:
                if self._first_live_change:
                    return CancelResult(operation_id, "switching", False)
                event.set()
                return CancelResult(operation_id, "requested", True)
            if state == "preview":
                event.set()
                record = self._previews.pop(operation_id, None)
                self._states[operation_id] = "canceled"
                if record is not None:
                    discard = record.verified
                result = CancelResult(operation_id, "canceled", True)
            elif state == "prepared":
                event.set()
                prepared = self._prepared.pop(operation_id, None)
                self._previews.pop(operation_id, None)
                self._states[operation_id] = "canceled"
                cleanup = prepared
                result = CancelResult(operation_id, "canceled", True)
            else:
                event.set()
                result = CancelResult(operation_id, "requested", True)
        if discard is not None:
            try:
                self._service().discard_verified(discard)
            except Exception:  # noqa: BLE001 - cleanup is best effort
                pass
        if cleanup is not None:
            try:
                cleanup_own_operation(cleanup.paths, cleanup.operation_identity)
            except Exception:  # noqa: BLE001 - never delete protection/old
                pass
        return result
