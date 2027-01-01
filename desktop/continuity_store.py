"""Protected device-side continuity ledger for WD1 batch 05.

The ledger is deliberately separate from backup packages, the business SQLite
database, credentials and the schedule record.  It stores only device/scope
identities, operation phases, frozen package bindings and confirmed coverage
facts.  No file paths, passwords, endpoints or remote content are put in a
public status DTO.

All writes go through the same restricted current-user directory and atomic
replace primitives used by the existing private stores.  A checksum detects a
truncated or edited ledger; a corrupt/unreadable ledger is never treated as an
empty successful state.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STORE_DIR_NAME = "continuity-store"
LEDGER_FILE_NAME = "continuity.json"
LEDGER_VERSION = 1
MAX_LEDGER_BYTES = 2 * 1024 * 1024
MAX_OPERATIONS = 128
MAX_SCOPES = 128
CONTINUITY_STORE_LOCK = threading.RLock()

ROLLBACK_FAILURE_OUTCOMES = frozenset(
    {"rolled_back", "failed_keep_old", "canceled"}
)
RECOVERY_FAILURE_OUTCOMES = frozenset(
    {"reopen_failed", "recovery_required"}
)
REMOTE_KINDS = frozenset({"webdav", "nextcloud"})


class ContinuityStoreError(RuntimeError):
    """Controlled continuity-ledger refusal with a stable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _utc_text(moment: datetime | None = None) -> str:
    value = (moment or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _checksum(state: dict[str, Any]) -> str:
    payload = {key: value for key, value in state.items() if key != "checksum"}
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _token() -> str:
    return secrets.token_hex(16)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical_target_url(url: object) -> str:
    """Canonical HTTPS target URL: lower scheme/host, default port omitted.

    The credential store already normalizes to ``https://host[:port]/literal/``
    with a trailing slash.  Re-applying that normalization here ensures T is
    canonical even when a lower layer passes a raw endpoint string, and an
    explicit default port (443) maps to the same target as the omitted port.
    """
    from webdav_credentials import WebdavCredentialError, normalize_collection_url

    try:
        normalized = normalize_collection_url(url)
    except WebdavCredentialError as exc:
        raise ContinuityStoreError(
            "CONTINUITY_TARGET_INVALID", "目标身份不合法"
        ) from exc
    parts = urllib.parse.urlsplit(normalized)
    netloc = parts.netloc
    if parts.port == 443 and netloc.endswith(":443"):
        netloc = netloc[:-4]
    return f"https://{netloc}{parts.path}"


def target_key(kind: str, url: str, username: str) -> str:
    """Opaque protected canonical target identity (kind/URL/account)."""
    if not isinstance(kind, str) or kind not in REMOTE_KINDS:
        raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "目标类型不合法")
    if not isinstance(username, str) or not username:
        raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "目标身份不合法")
    from webdav_credentials import WebdavCredentialError, _validate_username

    try:
        account = _validate_username(username)
    except WebdavCredentialError as exc:
        raise ContinuityStoreError(
            "CONTINUITY_TARGET_INVALID", "目标身份不合法"
        ) from exc
    canonical_url = _canonical_target_url(url)
    return _sha256_text(
        json.dumps(
            {"kind": kind, "url": canonical_url, "username": account},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )


def _scope_key(
    device_id: str,
    generation: str,
    profile_id: str | None,
    kind: str,
    target: str,
    config_generation: str,
) -> str:
    return _sha256_text(
        json.dumps(
            {
                "device": device_id,
                "generation": generation,
                "profile": profile_id,
                "kind": kind,
                "target": target,
                "config": config_generation,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )


def _copy(value: Any) -> Any:
    return copy.deepcopy(value)


def _prune_state(
    state: dict[str, Any],
    *,
    max_operations: int = MAX_OPERATIONS,
    max_scopes: int = MAX_SCOPES,
) -> None:
    """Bound device-ledger growth without dropping unresolved operations.

    Confirmed/terminal operation history and old scopes are retained up to a
    bounded window; unresolved operations are always kept for reconciliation.
    Current-generation scopes are retained first so coverage/history for the
    active archive stays intact.
    """
    operations = state.get("operations")
    if isinstance(operations, dict) and len(operations) > max_operations:
        unresolved = {
            key
            for key, value in operations.items()
            if isinstance(value, dict)
            and value.get("stage")
            in ("intent", "frozen", "uploading", "pending_result")
        }
        terminal = [
            key for key in operations if key not in unresolved
        ]
        terminal.sort(
            key=lambda key: str(
                (operations[key] or {}).get("updated_at")
                or (operations[key] or {}).get("created_at")
                or ""
            ),
            reverse=True,
        )
        keep = set(unresolved)
        keep.update(terminal[: max(0, max_operations - len(keep))])
        state["operations"] = {
            key: value for key, value in operations.items() if key in keep
        }
    scopes = state.get("scopes")
    if isinstance(scopes, dict) and len(scopes) > max_scopes:
        current = [
            key
            for key, value in scopes.items()
            if isinstance(value, dict)
            and value.get("generation") == state.get("generation")
            and value.get("profile_id") == state.get("profile_id")
        ]
        others = [key for key in scopes if key not in set(current)]
        others.sort(
            key=lambda key: str(
                (scopes[key] or {}).get("updated_at")
                or (scopes[key] or {}).get("created_at")
                or ""
            ),
            reverse=True,
        )
        keep = set(current)
        keep.update(others[: max(0, max_scopes - len(keep))])
        state["scopes"] = {
            key: value for key, value in scopes.items() if key in keep
        }


class ContinuityStore:
    """One atomic protected ledger under ``credential_root``."""

    def __init__(self, credential_root: str | Path, *, clock=None):
        root = Path(credential_root)
        if not root.is_absolute():
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_INVALID", "接续账本根必须是绝对路径"
            )
        self.credential_root = root
        self.store_dir = root / STORE_DIR_NAME
        self.path = self.store_dir / LEDGER_FILE_NAME
        self._clock = clock

    def _now(self) -> str:
        return _utc_text(self._clock() if callable(self._clock) else None)

    # -- protected persistence ------------------------------------------
    def _new_state(self) -> dict[str, Any]:
        now = self._now()
        return {
            "version": LEDGER_VERSION,
            "device_id": _token(),
            "generation": _token(),
            "profile_id": None,
            "observed_n": None,
            "created_at": now,
            "updated_at": now,
            "scopes": {},
            "operations": {},
            "restore": None,
            "last_restore_completed": None,
            "configs": {},
            "config_transitions": {},
            "last_local_success": None,
            "plan_success": None,
            "last_failure": None,
            "checksum": "",
        }

    def _read_file(self) -> bytes | None:
        from app.local import credentials

        try:
            attributes = credentials._raw_attributes(self.path)
        except Exception as exc:  # noqa: BLE001 - unverifiable is a refusal
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_UNAVAILABLE", "本机接续账本不可读取"
            ) from exc
        if attributes is None:
            return None
        try:
            owner_sid = credentials._validate_raw_aliases(self.path)
            root_handle = credentials._open_managed_dir(
                self.credential_root, owner_sid
            )
            try:
                dir_handle = credentials._open_managed_dir(
                    self.store_dir, owner_sid
                )
                try:
                    handle = credentials._open_verified_file(
                        self.path, owner_sid, "接续账本"
                    )
                    try:
                        raw = credentials._read_file_bounded(
                            handle, "接续账本"
                        )
                    finally:
                        credentials._kernel32.CloseHandle(handle)
                finally:
                    credentials._kernel32.CloseHandle(dir_handle)
            finally:
                credentials._kernel32.CloseHandle(root_handle)
        except ContinuityStoreError:
            raise
        except Exception as exc:  # noqa: BLE001 - unsafe/corrupt ledger
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本不可读取或已损坏"
            ) from exc
        if len(raw) > MAX_LEDGER_BYTES:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本超过大小上限"
            )
        return raw

    def _load_under_lock(self, *, create: bool) -> dict[str, Any]:
        raw = self._read_file()
        if raw is None:
            if not create:
                return self._new_state()
            state = self._new_state()
            self._write_under_lock(state)
            return state
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本格式损坏"
            ) from exc
        if not isinstance(data, dict) or data.get("version") != LEDGER_VERSION:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本版本或结构不合法"
            )
        checksum = data.get("checksum")
        if (
            not isinstance(checksum, str)
            or not hmac.compare_digest(str(checksum), _checksum(data))
        ):
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本完整性校验失败"
            )
        required_types = (
            ("device_id", str),
            ("generation", str),
            ("scopes", dict),
            ("operations", dict),
            ("configs", dict),
            ("config_transitions", dict),
        )
        for key, expected in required_types:
            if not isinstance(data.get(key), expected):
                raise ContinuityStoreError(
                    "CONTINUITY_LEDGER_CORRUPT", "本机接续账本字段不合法"
                )
        if not data["device_id"] or not data["generation"]:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本身份不合法"
            )
        if data.get("profile_id") is not None and not isinstance(
            data.get("profile_id"), str
        ):
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本档案标识不合法"
            )
        if data.get("restore") is not None and not isinstance(
            data.get("restore"), dict
        ):
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本恢复状态不合法"
            )
        if data.get("plan_success") is not None and not isinstance(
            data.get("plan_success"), dict
        ):
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本计划状态不合法"
            )
        if data.get("last_local_success") is not None and not isinstance(
            data.get("last_local_success"), dict
        ):
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本本地状态不合法"
            )
        data.setdefault("observed_n", None)
        data.setdefault("last_restore_completed", None)
        data.setdefault("last_failure", None)
        return data

    def _write_under_lock(self, state: dict[str, Any]) -> None:
        from backup_chain import BackupChainError, write_private_json

        payload_state = _copy(state)
        payload_state["updated_at"] = self._now()
        payload = b""
        for max_operations, max_scopes in (
            (MAX_OPERATIONS, MAX_SCOPES),
            (32, 32),
            (8, 8),
        ):
            _prune_state(
                payload_state,
                max_operations=max_operations,
                max_scopes=max_scopes,
            )
            payload_state["checksum"] = _checksum(payload_state)
            payload = _canonical(payload_state)
            if len(payload) <= MAX_LEDGER_BYTES:
                break
        else:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_WRITE_FAILED", "本机接续账本超过大小上限"
            )
        last_error: Exception | None = None
        for attempt in range(4):
            try:
                write_private_json(
                    self.path,
                    self.store_dir,
                    self.credential_root,
                    payload,
                    reissue=True,
                )
                last_error = None
                break
            except ContinuityStoreError:
                raise
            except PermissionError as exc:
                last_error = exc
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 3:
                    break
                time.sleep(0.005 * (attempt + 1))
            except (BackupChainError, OSError, Exception) as exc:  # noqa: BLE001
                last_error = exc
                break
        if last_error is not None:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_WRITE_FAILED", "无法保存本机接续账本"
            ) from last_error
        state.clear()
        state.update(payload_state)

    # -- public state / identity -----------------------------------------
    def load(self) -> dict[str, Any]:
        with CONTINUITY_STORE_LOCK:
            return _copy(self._load_under_lock(create=True))

    def snapshot(self) -> dict[str, Any]:
        with CONTINUITY_STORE_LOCK:
            return _copy(self._load_under_lock(create=True))

    def sync_archive(
        self,
        profile_id: str | None,
        *,
        observed_n: int | None = None,
    ) -> dict[str, Any]:
        """Keep D and G on normal restart; rotate G when the archive changes.

        A pending restore is isolated: startup must not treat the newly
        installed files as a normal archive change before the restore is
        confirmed or safely rolled back.
        """
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            changed = False
            if state.get("restore") is None:
                if state.get("profile_id") != profile_id:
                    state["profile_id"] = profile_id
                    state["generation"] = _token()
                    changed = True
                if (
                    type(observed_n) is int
                    and observed_n >= 0
                    and state.get("observed_n") != observed_n
                ):
                    state["observed_n"] = observed_n
                    changed = True
                if changed:
                    self._write_under_lock(state)
            elif type(observed_n) is int and observed_n >= 0:
                # Do not compare the old scope K with the pending archive.
                if state.get("observed_n") != observed_n:
                    state["observed_n"] = observed_n
                    self._write_under_lock(state)
            return _copy(state)

    def ensure(self, profile_id: str | None = None, *, observed_n=None) -> dict:
        return self.sync_archive(profile_id, observed_n=observed_n)

    def _assert_ready_locked(
        self, state: dict[str, Any], category: str | None = None
    ) -> None:
        if state.get("restore") is not None:
            raise ContinuityStoreError(
                "CONTINUITY_RESTORE_PENDING", "恢复尚未确认完成，旧覆盖已隔离"
            )
        pending = state.get("config_transitions") or {}
        if not pending:
            return
        # A pending remote credential transition isolates that remote target;
        # it must never block a local-folder backup.  ``None`` keeps the
        # conservative check for callers that ask globally.
        if category is None or (
            category in REMOTE_KINDS and category in pending
        ):
            raise ContinuityStoreError(
                "CONTINUITY_CONFIG_PENDING", "目标配置保存未确认，旧配置已隔离"
            )

    def config_pending(self, kind: str | None = None) -> bool:
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            transitions = state.get("config_transitions") or {}
            if kind is None:
                return bool(transitions)
            return bool(transitions.get(kind))

    def mark_config_pending(
        self,
        kind: str,
        *,
        old_generation: str | None,
        new_generation: str,
        target: str,
    ) -> None:
        if kind not in REMOTE_KINDS:
            raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "目标类型不合法")
        if not isinstance(new_generation, str) or not new_generation:
            raise ContinuityStoreError("CONTINUITY_CONFIG_INVALID", "配置代不合法")
        if not isinstance(target, str) or not target:
            raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "目标身份不合法")
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            transitions = state.setdefault("config_transitions", {})
            transitions[kind] = {
                "state": "pending",
                "old_generation": old_generation
                if isinstance(old_generation, str)
                else None,
                "new_generation": new_generation,
                "target": target,
                "started_at": self._now(),
            }
            self._write_under_lock(state)

    def complete_config_transition(
        self, kind: str, *, new_generation: str, target: str
    ) -> dict[str, Any]:
        if kind not in REMOTE_KINDS:
            raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "目标类型不合法")
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            transitions = state.setdefault("config_transitions", {})
            pending = transitions.get(kind)
            if (
                not isinstance(pending, dict)
                or pending.get("new_generation") != new_generation
                or pending.get("target") != target
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_CONFIG_PENDING", "目标配置保存未确认，无法启用新配置代"
                )
            transitions.pop(kind, None)
            state.setdefault("configs", {})[kind] = {
                "generation": new_generation,
                "target": target,
                "confirmed_at": self._now(),
            }
            state.pop("last_failure", None)
            self._write_under_lock(state)
            return _copy(state)

    def cancel_config_transition(self, kind: str) -> None:
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            transitions = state.setdefault("config_transitions", {})
            if transitions.pop(kind, None) is not None:
                self._write_under_lock(state)

    # -- operations / frozen upload evidence -----------------------------
    def _active_scope(
        self,
        state: dict[str, Any],
        kind: str,
        target: str,
        config_generation: str,
    ) -> tuple[str, dict[str, Any] | None]:
        key = _scope_key(
            state["device_id"],
            state["generation"],
            state.get("profile_id"),
            kind,
            target,
            config_generation,
        )
        scope = (state.get("scopes") or {}).get(key)
        return key, scope if isinstance(scope, dict) else None

    def begin_operation(
        self,
        operation_id: str,
        *,
        kind: str,
        category: str,
        target: str,
        config_generation: str = "",
        trigger: str = "manual",
        plan_revision: int | None = None,
        policy_generation: str | None = None,
        request_id: str | None = None,
        allow_restore_pending: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(operation_id, str) or not operation_id:
            raise ContinuityStoreError(
                "CONTINUITY_OPERATION_INVALID", "接续操作标识不合法"
            )
        if category not in REMOTE_KINDS and category != "local":
            raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "目标类型不合法")
        if trigger not in ("manual", "scheduled"):
            raise ContinuityStoreError(
                "CONTINUITY_TRIGGER_INVALID", "操作触发来源不合法"
            )
        if trigger == "scheduled":
            if type(plan_revision) is not int or plan_revision < 0:
                raise ContinuityStoreError(
                    "CONTINUITY_TRIGGER_INVALID",
                    "计划操作缺少有效计划修订",
                )
        elif plan_revision is not None:
            raise ContinuityStoreError(
                "CONTINUITY_TRIGGER_INVALID",
                "手动操作不能携带计划修订",
            )
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            if not allow_restore_pending:
                self._assert_ready_locked(state, category)
            if category in REMOTE_KINDS:
                if not isinstance(target, str) or not target:
                    raise ContinuityStoreError(
                        "CONTINUITY_TARGET_INVALID", "目标身份不合法"
                    )
                if not isinstance(config_generation, str) or not config_generation:
                    raise ContinuityStoreError(
                        "CONTINUITY_CONFIG_INVALID", "配置代缺失"
                    )
                configured = (state.get("configs") or {}).get(category)
                if isinstance(configured, dict) and (
                    configured.get("generation") != config_generation
                    or configured.get("target") != target
                ):
                    raise ContinuityStoreError(
                        "CONTINUITY_SCOPE_CHANGED",
                        "当前目标配置代与操作不一致",
                    )
            else:
                if not isinstance(target, str) or not target:
                    target = "local"
                if not isinstance(config_generation, str):
                    config_generation = ""
            scope_key = _scope_key(
                state["device_id"],
                state["generation"],
                state.get("profile_id"),
                category,
                target,
                config_generation,
            )
            now = self._now()
            record = {
                "operation_id": operation_id,
                "request_id": request_id if isinstance(request_id, str) else None,
                "kind": str(kind),
                "category": category,
                "trigger": trigger,
                "scope_key": scope_key,
                "device_id": state["device_id"],
                "generation": state["generation"],
                "profile_id": state.get("profile_id"),
                "target": target,
                "config_generation": config_generation,
                "plan_revision": plan_revision,
                "policy_generation": policy_generation
                if isinstance(policy_generation, str)
                else None,
                "stage": "intent",
                "created_at": now,
                "updated_at": now,
                "snapshot_id": None,
                "n": None,
                "package_sha256": None,
                "package_size": None,
                "target_name": None,
                "manifest_created_at": None,
                "confirmed_at": None,
                "last_error": None,
                "proof_kind": None,
                "remote_sha256": None,
                "remote_size": None,
            }
            existing = (state.get("operations") or {}).get(operation_id)
            if existing is not None:
                if (
                    existing.get("scope_key") != scope_key
                    or existing.get("kind") != record["kind"]
                    or existing.get("category") != category
                ):
                    raise ContinuityStoreError(
                        "CONTINUITY_OPERATION_CONFLICT", "同一恢复操作标识对应不同作用域"
                    )
                return _copy(existing)
            state.setdefault("operations", {})[operation_id] = record
            self._write_under_lock(state)
            return _copy(record)

    def _stale_operation_locked(
        self, state: dict[str, Any], op: dict[str, Any], code: str
    ) -> None:
        op["stage"] = "stale"
        op["last_error"] = code
        op["updated_at"] = self._now()
        self._write_under_lock(state)

    def freeze_operation(
        self,
        operation_id: str,
        *,
        snapshot_id: str,
        n: int,
        package_sha256: str,
        package_size: int,
        target_name: str,
        manifest_created_at: str | None = None,
        lineage_id: str | None = None,
    ) -> dict[str, Any]:
        if (
            not isinstance(snapshot_id, str)
            or not snapshot_id
            or type(n) is not int
            or n < 0
            or not isinstance(package_sha256, str)
            or len(package_sha256) != 64
            or type(package_size) is not int
            or package_size <= 0
            or not isinstance(target_name, str)
            or not target_name
        ):
            raise ContinuityStoreError(
                "CONTINUITY_FREEZE_INVALID", "冻结记录字段不合法"
            )
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_UNKNOWN", "接续操作不存在"
                )
            if op.get("stage") == "frozen":
                if (
                    op.get("snapshot_id") == snapshot_id
                    and op.get("n") == n
                    and op.get("package_sha256") == package_sha256
                    and op.get("package_size") == package_size
                    and op.get("target_name") == target_name
                    and (
                        lineage_id is None
                        or lineage_id == op.get("profile_id")
                    )
                ):
                    return _copy(op)
                raise ContinuityStoreError(
                    "CONTINUITY_FREEZE_CONFLICT", "冻结记录不一致"
                )
            if op.get("stage") != "intent":
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED", "操作状态已失效"
                )
            try:
                self._assert_ready_locked(state, op.get("category"))
            except ContinuityStoreError:
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise
            if (
                op.get("generation") != state.get("generation")
                or op.get("profile_id") != state.get("profile_id")
                or op.get("device_id") != state.get("device_id")
            ):
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED", "作用域已变化，冻结记录拒绝"
                )
            if lineage_id is not None and (
                not isinstance(lineage_id, str)
                or not lineage_id
                or lineage_id != op.get("profile_id")
            ):
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED", "快照档案谱系与当前作用域不符"
                )
            expected_scope = _scope_key(
                state["device_id"],
                state["generation"],
                state.get("profile_id"),
                op["category"],
                op["target"],
                op["config_generation"],
            )
            if expected_scope != op.get("scope_key"):
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED", "作用域已变化，冻结记录拒绝"
                )
            configured = (state.get("configs") or {}).get(op.get("category"))
            if isinstance(configured, dict) and (
                configured.get("generation") != op.get("config_generation")
                or configured.get("target") != op.get("target")
            ):
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED",
                    "当前目标配置代已变化，冻结记录拒绝",
                )
            now = self._now()
            op.update(
                {
                    "stage": "frozen",
                    "snapshot_id": snapshot_id,
                    "n": n,
                    "package_sha256": package_sha256,
                    "package_size": package_size,
                    "target_name": target_name,
                    "manifest_created_at": manifest_created_at
                    if isinstance(manifest_created_at, str)
                    else None,
                    "updated_at": now,
                }
            )
            state["observed_n"] = max(
                int(state.get("observed_n") or 0), n
            )
            self._write_under_lock(state)
            return _copy(op)

    def mark_uploading(
        self,
        operation_id: str,
        *,
        package_sha256: str,
        package_size: int,
        target_name: str,
    ) -> dict[str, Any]:
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_UNKNOWN", "接续操作不存在"
                )
            try:
                self._assert_ready_locked(state, op.get("category"))
            except ContinuityStoreError:
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise
            if (
                op.get("generation") != state.get("generation")
                or op.get("profile_id") != state.get("profile_id")
                or op.get("device_id") != state.get("device_id")
            ):
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED", "上传前作用域已变化"
                )
            expected_scope = _scope_key(
                state["device_id"],
                state["generation"],
                state.get("profile_id"),
                op["category"],
                op["target"],
                op["config_generation"],
            )
            if expected_scope != op.get("scope_key"):
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED", "上传前作用域已变化"
                )
            configured = (state.get("configs") or {}).get(op.get("category"))
            if isinstance(configured, dict) and (
                configured.get("generation") != op.get("config_generation")
                or configured.get("target") != op.get("target")
            ):
                self._stale_operation_locked(
                    state, op, "CONTINUITY_SCOPE_CHANGED"
                )
                raise ContinuityStoreError(
                    "CONTINUITY_SCOPE_CHANGED",
                    "上传前目标配置代已变化",
                )
            if (
                op.get("stage") == "uploading"
                and op.get("package_sha256") == package_sha256
                and op.get("package_size") == package_size
                and op.get("target_name") == target_name
            ):
                return _copy(op)
            if (
                op.get("stage") != "frozen"
                or op.get("package_sha256") != package_sha256
                or op.get("package_size") != package_size
                or op.get("target_name") != target_name
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_FREEZE_MISMATCH", "上传前原包或目标名与冻结记录不符"
                )
            now = self._now()
            op["stage"] = "uploading"
            op["upload_started_at"] = now
            op["updated_at"] = now
            self._write_under_lock(state)
            return _copy(op)

    def _scope_for_operation(
        self, state: dict[str, Any], op: dict[str, Any]
    ) -> dict[str, Any]:
        scopes = state.setdefault("scopes", {})
        scope = scopes.get(op["scope_key"])
        if not isinstance(scope, dict):
            scope = {
                "scope_key": op["scope_key"],
                "device_id": op["device_id"],
                "generation": op["generation"],
                "profile_id": op.get("profile_id"),
                "target_kind": op["category"],
                "target": op["target"],
                "config_generation": op["config_generation"],
                "coverage": {
                    "k": None,
                    "snapshot_id": None,
                    "package_sha256": None,
                    "package_size": None,
                    "confirmed_at": None,
                    "established_by": None,
                    "adopted_at": None,
                },
                "last_confirmed_upload": None,
                "last_adoption": None,
                "last_failure": None,
                "created_at": self._now(),
                "updated_at": self._now(),
            }
            scopes[op["scope_key"]] = scope
        scope.setdefault(
            "coverage",
            {
                "k": None,
                "snapshot_id": None,
                "package_sha256": None,
                "package_size": None,
                "confirmed_at": None,
                "established_by": None,
                "adopted_at": None,
            },
        )
        scope.setdefault("last_confirmed_upload", None)
        scope.setdefault("last_adoption", None)
        scope.setdefault("last_failure", None)
        return scope

    def _operation_in_current_scope(
        self, state: dict[str, Any], op: dict[str, Any]
    ) -> bool:
        if (
            state.get("restore") is not None
            or op.get("device_id") != state.get("device_id")
            or op.get("generation") != state.get("generation")
            or op.get("profile_id") != state.get("profile_id")
        ):
            return False
        category = op.get("category")
        if category in REMOTE_KINDS:
            if (state.get("config_transitions") or {}).get(category) is not None:
                return False
            configured = (state.get("configs") or {}).get(category)
            if isinstance(configured, dict):
                if (
                    configured.get("generation") != op.get("config_generation")
                    or configured.get("target") != op.get("target")
                ):
                    return False
        expected = _scope_key(
            state["device_id"],
            state["generation"],
            state.get("profile_id"),
            op["category"],
            op["target"],
            op["config_generation"],
        )
        return expected == op.get("scope_key")

    @staticmethod
    def _operation_binding_valid(op: dict[str, Any]) -> bool:
        trigger = op.get("trigger")
        plan_revision = op.get("plan_revision")
        if trigger == "scheduled":
            if type(plan_revision) is not int or plan_revision < 0:
                return False
        elif trigger == "manual":
            if plan_revision is not None:
                return False
        else:
            return False
        return bool(
            isinstance(op.get("device_id"), str)
            and op.get("device_id")
            and isinstance(op.get("generation"), str)
            and op.get("generation")
            and isinstance(op.get("profile_id"), str)
            and op.get("profile_id")
            and isinstance(op.get("scope_key"), str)
            and op.get("scope_key")
        )

    def inspect_operation(self, operation_id: str) -> dict[str, Any]:
        """Read one operation's persisted/current scope fact without writing."""
        with CONTINUITY_STORE_LOCK:
            try:
                state = self._load_under_lock(create=False)
            except ContinuityStoreError as exc:
                return {
                    "state": "ledger_corrupt",
                    "scope_current": False,
                    "error_code": exc.code,
                }
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                return {
                    "state": "unknown",
                    "scope_current": False,
                    "error_code": "CONTINUITY_OPERATION_UNKNOWN",
                }
            current = self._operation_in_current_scope(state, op)
            scope_key = op.get("scope_key")
            scope = (
                (state.get("scopes") or {}).get(scope_key)
                if isinstance(scope_key, str)
                else None
            )
            coverage = (
                scope.get("coverage") if isinstance(scope, dict) else {}
            ) or {}
            return {
                "state": str(op.get("stage") or "unknown"),
                "scope_current": current,
                "confirmed": op.get("stage") == "confirmed",
                "k": coverage.get("k"),
                "error_code": op.get("last_error"),
            }

    def invalidate_operation(self, operation_id: str, code: str) -> None:
        """Retire one in-flight operation so its late result cannot confirm."""
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                return
            if op.get("stage") in ("intent", "frozen", "uploading", "pending_result"):
                op["stage"] = "stale"
                op["last_error"] = str(code or "CONTINUITY_RESULT_STALE")[:80]
                op["updated_at"] = self._now()
                self._write_under_lock(state)

    def retire_operations(
        self, operation_ids: list[str], *, code: str = "HOST_RETIRED"
    ) -> None:
        if not operation_ids:
            return
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            changed = False
            operations = state.get("operations") or {}
            for operation_id in operation_ids:
                op = operations.get(operation_id)
                if not isinstance(op, dict):
                    continue
                if op.get("stage") in (
                    "intent",
                    "frozen",
                    "uploading",
                    "pending_result",
                ):
                    op["stage"] = "stale"
                    op["last_error"] = str(code or "HOST_RETIRED")[:80]
                    op["updated_at"] = self._now()
                    changed = True
            if changed:
                self._write_under_lock(state)

    def record_upload_proof(
        self,
        operation_id: str,
        *,
        remote_name: str,
        remote_size: int,
        remote_sha256: str,
        active_operation_ids: set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                return {"state": "unknown", "scope_current": False}
            if not self._operation_binding_valid(op):
                return {
                    "state": "stale",
                    "scope_current": False,
                    "updated_k": False,
                    "error_code": "CONTINUITY_OPERATION_INVALID",
                }
            stage = str(op.get("stage") or "")
            if stage in ("stale", "failed", "canceled", "superseded"):
                return {
                    "state": "stale",
                    "scope_current": False,
                    "updated_k": False,
                    "error_code": str(
                        op.get("last_error") or "CONTINUITY_RESULT_STALE"
                    ),
                }
            scope_current = self._operation_in_current_scope(state, op)
            if not scope_current:
                if stage != "confirmed":
                    op["stage"] = "stale"
                    op["last_error"] = "CONTINUITY_RESULT_STALE"
                    op["updated_at"] = self._now()
                    self._write_under_lock(state)
                return {
                    "state": "stale",
                    "scope_current": False,
                    "updated_k": False,
                    "error_code": "CONTINUITY_RESULT_STALE",
                }
            if stage == "confirmed":
                scope = self._scope_for_operation(state, op)
                return {
                    "state": "confirmed",
                    "scope_current": True,
                    "duplicate": True,
                    "updated_k": False,
                    "k": scope["coverage"].get("k"),
                    "confirmed_at": scope.get("last_confirmed_upload", {}).get("at")
                    if isinstance(scope.get("last_confirmed_upload"), dict)
                    else None,
                }
            if stage in ("intent", "frozen"):
                # A frozen operation was never sent: transport proof cannot
                # confirm it.  Leave the prepared state untouched.
                return {
                    "state": "unsent",
                    "scope_current": True,
                    "updated_k": False,
                    "error_code": "CONTINUITY_UPLOAD_NOT_SENT",
                }
            if stage not in ("uploading", "pending_result"):
                return {
                    "state": "unsent",
                    "scope_current": True,
                    "updated_k": False,
                    "error_code": "CONTINUITY_OPERATION_INVALID",
                }
            valid_proof = (
                isinstance(remote_name, str)
                and bool(remote_name)
                and type(remote_size) is int
                and remote_size > 0
                and isinstance(remote_sha256, str)
                and len(remote_sha256) == 64
                and remote_name == op.get("target_name")
                and remote_size == op.get("package_size")
                and remote_sha256 == op.get("package_sha256")
            )
            if not valid_proof:
                now = self._now()
                op["stage"] = "pending_result"
                op["last_error"] = "CONTINUITY_PROOF_MISMATCH"
                op["updated_at"] = now
                scope = self._scope_for_operation(state, op)
                scope["last_failure"] = {
                    "at": now,
                    "code": "CONTINUITY_PROOF_MISMATCH",
                }
                self._write_under_lock(state)
                return {
                    "state": "pending",
                    "scope_current": True,
                    "updated_k": False,
                    "error_code": "CONTINUITY_PROOF_MISMATCH",
                }
            now = self._now()
            op["stage"] = "confirmed"
            op["confirmed_at"] = now
            op["updated_at"] = now
            op["proof_kind"] = "sha256"
            op["remote_sha256"] = remote_sha256
            op["remote_size"] = remote_size
            op.pop("last_error", None)
            scope = self._scope_for_operation(state, op)
            coverage = scope["coverage"]
            previous_k = coverage.get("k")
            updated_k = False
            n = int(op["n"])
            if (
                type(previous_k) is not int
                or n > previous_k
            ):
                coverage.update(
                    {
                        "k": n,
                        "snapshot_id": op["snapshot_id"],
                        "package_sha256": op["package_sha256"],
                        "package_size": op["package_size"],
                        "confirmed_at": now,
                        "established_by": "upload",
                        "adopted_at": None,
                    }
                )
                scope["last_confirmed_upload"] = {
                    "at": now,
                    "n": n,
                    "snapshot_id": op["snapshot_id"],
                    "package_sha256": op["package_sha256"],
                    "package_size": op["package_size"],
                    "target_name": op["target_name"],
                }
                updated_k = True
            # An older/late result is recorded as history only; it never
            # regresses K or refreshes the confirmed-upload time.
            scope.pop("last_failure", None)
            scope["updated_at"] = now
            # A later complete proof for K>=N resolves older unresolved
            # pending/unsent-live observations in the same scope while keeping
            # their history; live operations are never superseded.
            active_ids = (
                {str(value) for value in active_operation_ids}
                if active_operation_ids is not None
                else set()
            )
            for other_id, other in (state.get("operations") or {}).items():
                if other_id == operation_id or not isinstance(other, dict):
                    continue
                if other.get("scope_key") != op.get("scope_key"):
                    continue
                if other.get("stage") not in (
                    "pending_result",
                    "uploading",
                ):
                    continue
                other_n = other.get("n")
                if type(other_n) is not int or other_n > n:
                    continue
                if str(other_id) in active_ids:
                    continue
                other["stage"] = "superseded"
                other["superseded_by"] = operation_id
                other["superseded_at"] = now
                other["updated_at"] = now
            self._write_under_lock(state)
            return {
                "state": "confirmed",
                "scope_current": True,
                "duplicate": False,
                "updated_k": updated_k,
                "k": coverage.get("k"),
                "confirmed_at": (
                    scope.get("last_confirmed_upload", {}).get("at")
                    if isinstance(scope.get("last_confirmed_upload"), dict)
                    else None
                ),
            }

    def record_upload_unproven(
        self,
        operation_id: str,
        *,
        reason_code: str,
        proof_kind: str | None = None,
        remote_name: str | None = None,
    ) -> dict[str, Any]:
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                return {"state": "unknown", "scope_current": False}
            if op.get("stage") in ("stale", "failed", "canceled", "superseded"):
                return {
                    "state": "stale",
                    "scope_current": False,
                    "updated_k": False,
                    "error_code": str(
                        op.get("last_error") or "CONTINUITY_RESULT_STALE"
                    ),
                }
            scope_current = self._operation_in_current_scope(state, op)
            if not scope_current:
                if op.get("stage") not in ("confirmed",):
                    op["stage"] = "stale"
                    op["last_error"] = "CONTINUITY_RESULT_STALE"
                    op["updated_at"] = self._now()
                    self._write_under_lock(state)
                return {
                    "state": "stale",
                    "scope_current": False,
                    "updated_k": False,
                    "error_code": "CONTINUITY_RESULT_STALE",
                }
            now = self._now()
            if op.get("stage") == "confirmed":
                return {
                    "state": "confirmed",
                    "scope_current": True,
                    "updated_k": False,
                }
            if op.get("stage") not in ("uploading", "pending_result"):
                return {
                    "state": "unsent",
                    "scope_current": True,
                    "updated_k": False,
                    "error_code": "CONTINUITY_UPLOAD_NOT_SENT",
                }
            reason = str(reason_code or "BACKUP_UPLOAD_UNVERIFIED")[:80]
            if (
                op.get("stage") == "pending_result"
                and op.get("last_error") == reason
                and op.get("proof_kind") == proof_kind
                and op.get("remote_name") == remote_name
            ):
                scope = self._scope_for_operation(state, op)
                return {
                    "state": "pending_result",
                    "scope_current": True,
                    "updated_k": False,
                    "k": scope["coverage"].get("k"),
                    "error_code": reason,
                }
            op["stage"] = "pending_result"
            op["last_error"] = reason
            op["proof_kind"] = proof_kind
            op["remote_name"] = remote_name
            op["updated_at"] = now
            scope = self._scope_for_operation(state, op)
            scope["last_failure"] = {
                "at": now,
                "code": op["last_error"],
                "stage": "upload_pending_result",
            }
            self._write_under_lock(state)
            return {
                "state": "pending_result",
                "scope_current": True,
                "updated_k": False,
                "k": scope["coverage"].get("k"),
                "error_code": op["last_error"],
            }

    def record_operation_failure(
        self,
        operation_id: str,
        *,
        code: str,
        canceled: bool = False,
        sent: bool = False,
    ) -> dict[str, Any]:
        if sent:
            return self.record_upload_unproven(
                operation_id, reason_code=code or "BACKUP_UPLOAD_UNKNOWN"
            )
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                return {"state": "unknown", "scope_current": False}
            scope_current = self._operation_in_current_scope(state, op)
            stage = str(op.get("stage") or "")
            if stage in ("confirmed", "failed", "canceled", "superseded", "stale"):
                # Terminal facts are immutable; a late cancel/failure can
                # never downgrade a confirmed upload or rewrite failure.
                return {
                    "state": stage,
                    "scope_current": scope_current,
                    "error_code": op.get("last_error"),
                }
            now = self._now()
            if canceled:
                if stage in ("intent", "frozen"):
                    op["stage"] = "canceled"
                    op["last_error"] = None
                    op["updated_at"] = now
                    self._write_under_lock(state)
                    return {
                        "state": "canceled",
                        "scope_current": scope_current,
                        "error_code": None,
                    }
                # A cancel arriving after transmission began cannot prove the
                # package was not sent: keep the unresolved sent state.
                op["stage"] = "pending_result"
                op["last_error"] = str(
                    op.get("last_error") or "BACKUP_UPLOAD_UNKNOWN"
                )[:80]
                op["updated_at"] = now
                self._write_under_lock(state)
                return {
                    "state": "pending_result",
                    "scope_current": scope_current,
                    "error_code": op.get("last_error"),
                }
            reason = str(code or "BACKUP_FAILED")[:80]
            if stage in ("uploading", "pending_result"):
                # Unknown transport/ledger outcomes are not explicit failures
                # and must not be downgraded into retryable failure state.
                if stage == "uploading":
                    op["stage"] = "pending_result"
                    op["updated_at"] = now
                    op["last_error"] = str(
                        op.get("last_error") or reason
                    )[:80]
                    self._write_under_lock(state)
                return {
                    "state": "pending_result",
                    "scope_current": scope_current,
                    "error_code": op.get("last_error") or reason,
                }
            op["stage"] = "failed"
            op["last_error"] = reason
            op["updated_at"] = now
            if scope_current:
                op["failed_at"] = now
                scope = self._scope_for_operation(state, op)
                scope["last_failure"] = {
                    "at": now,
                    "code": op["last_error"],
                    "stage": "operation_failed",
                }
            elif op.get("category") in REMOTE_KINDS:
                op["last_error"] = "CONTINUITY_RESULT_STALE"
            self._write_under_lock(state)
            return {
                "state": op["stage"],
                "scope_current": scope_current,
                "error_code": op["last_error"],
            }

    def record_local_success(
        self,
        operation_id: str,
        *,
        name: str,
        n: int | None = None,
        full: bool = True,
    ) -> dict[str, Any]:
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict) or op.get("category") != "local":
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_UNKNOWN", "本地备份操作不存在"
                )
            now = self._now()
            scope_current = self._operation_in_current_scope(state, op)
            op["stage"] = "completed" if scope_current else "stale"
            op["updated_at"] = now
            if scope_current:
                op["completed_at"] = now
                op["n"] = n
                facts = {
                    "at": now,
                    "name": str(name),
                    "n": n if type(n) is int else None,
                    "full": bool(full),
                    "trigger": op.get("trigger"),
                }
                state["last_local_success"] = facts
                if type(n) is int and n >= 0:
                    state["observed_n"] = max(
                        int(state.get("observed_n") or 0), n
                    )
            self._write_under_lock(state)
            return {
                "state": "completed" if scope_current else "stale",
                "scope_current": scope_current,
            }

    def record_plan_success(
        self,
        *,
        destination: str,
        name: str,
        full: bool,
    ) -> None:
        if destination not in ("local", "webdav", "nextcloud"):
            raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "计划目标不合法")
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            state["plan_success"] = {
                "at": self._now(),
                "destination": destination,
                "full": bool(full),
                "name": str(name),
            }
            self._write_under_lock(state)

    # -- restore generations and adoption --------------------------------
    def set_restore_context(self, operation_id: str, context: dict[str, Any]) -> None:
        if not isinstance(operation_id, str) or not operation_id:
            return
        self._restore_contexts = getattr(self, "_restore_contexts", {})
        self._restore_contexts[operation_id] = _copy(context)

    prepare_restore_context = set_restore_context

    def _restore_context_for(self, operation_id: str) -> dict[str, Any]:
        contexts = getattr(self, "_restore_contexts", {})
        value = contexts.pop(operation_id, None)
        return value if isinstance(value, dict) else {}

    def _save_restore_sink(self, transition: Any, state_name: str) -> None:
        transition_dict = (
            transition.as_dict() if hasattr(transition, "as_dict") else dict(transition)
        )
        operation_id = str(transition_dict.get("operation_id") or "")
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            restore = state.get("restore")
            if not isinstance(restore, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_RESTORE_PENDING", "恢复未决记录缺失"
                )
            if restore.get("operation_id") != operation_id:
                raise ContinuityStoreError(
                    "CONTINUITY_RESTORE_STALE", "恢复操作标识与未决记录不符"
                )
            restore["state"] = state_name
            restore["updated_at"] = self._now()
            self._write_under_lock(state)

    def restore_pending(self, transition: Any) -> None:
        transition_dict = (
            transition.as_dict() if hasattr(transition, "as_dict") else dict(transition)
        )
        operation_id = str(transition_dict.get("operation_id") or "")
        if not operation_id:
            raise ContinuityStoreError(
                "CONTINUITY_RESTORE_INVALID", "恢复接续标识不合法"
            )
        context = self._restore_context_for(operation_id)
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            existing = state.get("restore")
            if isinstance(existing, dict):
                if existing.get("operation_id") == operation_id:
                    return
                raise ContinuityStoreError(
                    "CONTINUITY_RESTORE_PENDING", "已有未决恢复操作"
                )
            now = self._now()
            state["restore"] = {
                "state": "pending",
                "operation_id": operation_id,
                "old_generation": state["generation"],
                "new_generation": _token(),
                "old_profile": state.get("profile_id"),
                "transition": transition_dict,
                "context": context,
                "started_at": now,
                "updated_at": now,
            }
            self._write_under_lock(state)

    def restore_installed(self, transition: Any) -> None:
        self._save_restore_sink(transition, "installed")

    def restore_reopened(self, transition: Any) -> None:
        self._save_restore_sink(transition, "reopened")

    def restore_failed(self, transition: Any, outcome: str) -> None:
        transition_dict = (
            transition.as_dict() if hasattr(transition, "as_dict") else dict(transition)
        )
        operation_id = str(transition_dict.get("operation_id") or "")
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            restore = state.get("restore")
            if not isinstance(restore, dict):
                return
            if restore.get("operation_id") != operation_id:
                return
            if outcome in ROLLBACK_FAILURE_OUTCOMES:
                state["restore"] = None
            elif outcome in RECOVERY_FAILURE_OUTCOMES:
                restore["state"] = "recovery_required"
                restore["last_outcome"] = str(outcome)
                restore["updated_at"] = self._now()
            else:
                restore["state"] = "recovery_required"
                restore["last_outcome"] = str(outcome)
                restore["updated_at"] = self._now()
            self._write_under_lock(state)

    def resolve_startup_restore_failure(
        self, operation_id: str | None, outcome: str
    ) -> bool:
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            restore = state.get("restore")
            if not isinstance(restore, dict):
                return False
            if (
                isinstance(operation_id, str)
                and operation_id
                and restore.get("operation_id") != operation_id
            ):
                return False
            if outcome in ROLLBACK_FAILURE_OUTCOMES:
                state["restore"] = None
                self._write_under_lock(state)
                return True
            if outcome in RECOVERY_FAILURE_OUTCOMES:
                restore["state"] = "recovery_required"
                restore["last_outcome"] = str(outcome)
                restore["updated_at"] = self._now()
                self._write_under_lock(state)
                return True
            return False

    def restore_committed(self, transition: Any) -> None:
        transition_dict = (
            transition.as_dict() if hasattr(transition, "as_dict") else dict(transition)
        )
        operation_id = str(transition_dict.get("operation_id") or "")
        with CONTINUITY_STORE_LOCK:
            state = self._load_under_lock(create=True)
            completed = state.get("last_restore_completed")
            if (
                isinstance(completed, dict)
                and completed.get("operation_id") == operation_id
                and completed.get("transition") == transition_dict
            ):
                return
            restore = state.get("restore")
            if not isinstance(restore, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_RESTORE_PENDING", "恢复未决记录缺失，拒绝切换代次"
                )
            if (
                restore.get("operation_id") != operation_id
                or restore.get("transition") != transition_dict
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_RESTORE_STALE", "恢复记录与提交操作不匹配"
                )
            target_continuity = transition_dict.get("target_continuity") or {}
            target_profile = target_continuity.get("lineage_id")
            if not isinstance(target_profile, str) or not target_profile:
                target_profile = state.get("profile_id")
            old_generation = restore.get("old_generation")
            old_profile = state.get("profile_id")
            new_generation = restore.get("new_generation")
            if not isinstance(new_generation, str) or not new_generation:
                new_generation = _token()
            context = restore.get("context")
            if not isinstance(context, dict):
                context = {}
            trusted = self._trusted_adoption(
                state, transition_dict, context
            )
            now = self._now()
            state["generation"] = new_generation
            state["profile_id"] = target_profile
            target_n = target_continuity.get("change_seq")
            if type(target_n) is int and target_n >= 0:
                state["observed_n"] = target_n
            state["restore"] = None
            state["last_restore_completed"] = {
                "operation_id": operation_id,
                "transition": transition_dict,
                "completed_at": now,
                "old_generation": old_generation,
                "new_generation": new_generation,
                "trusted_adoption": trusted,
            }
            if target_profile and target_profile != old_profile:
                # Different archive lineage must not inherit old upload time.
                previous_upload = None
            else:
                previous_upload = self._latest_upload_for_target(
                    state,
                    transition_dict,
                    context,
                    exclude_generation=new_generation,
                )
            if (
                isinstance(context.get("kind"), str)
                and context.get("kind") in REMOTE_KINDS
                and isinstance(context.get("target"), str)
                and isinstance(context.get("config_generation"), str)
                and context.get("config_generation")
            ):
                kind = context["kind"]
                target = context["target"]
                config_generation = context["config_generation"]
                scope_key = _scope_key(
                    state["device_id"],
                    new_generation,
                    state.get("profile_id"),
                    kind,
                    target,
                    config_generation,
                )
                scopes = state.setdefault("scopes", {})
                scope = scopes.get(scope_key)
                if not isinstance(scope, dict):
                    scope = {
                        "scope_key": scope_key,
                        "device_id": state["device_id"],
                        "generation": new_generation,
                        "profile_id": state.get("profile_id"),
                        "target_kind": kind,
                        "target": target,
                        "config_generation": config_generation,
                        "coverage": {
                            "k": None,
                            "snapshot_id": None,
                            "package_sha256": None,
                            "package_size": None,
                            "confirmed_at": None,
                            "established_by": None,
                            "adopted_at": None,
                        },
                        "last_confirmed_upload": previous_upload
                        if isinstance(previous_upload, dict)
                        else None,
                        "last_adoption": None,
                        "last_failure": None,
                        "created_at": now,
                        "updated_at": now,
                    }
                    scopes[scope_key] = scope
                else:
                    if previous_upload is not None and scope.get(
                        "last_confirmed_upload"
                    ) is None:
                        scope["last_confirmed_upload"] = previous_upload
                scope["updated_at"] = now
                if trusted:
                    adoption = {
                        "at": now,
                        "n": target_n if type(target_n) is int else None,
                        "snapshot_id": transition_dict.get("snapshot_id"),
                        "package_sha256": transition_dict.get("package_sha256"),
                        "package_size": transition_dict.get("package_bytes"),
                        "target_name": context.get("target_name"),
                    }
                    scope["last_adoption"] = adoption
                    coverage = scope["coverage"]
                    if (
                        type(target_n) is int
                        and target_n >= 0
                        and transition_dict.get("snapshot_id")
                        and transition_dict.get("package_sha256")
                    ):
                        coverage.update(
                            {
                                "k": target_n,
                                "snapshot_id": transition_dict["snapshot_id"],
                                "package_sha256": transition_dict["package_sha256"],
                                "package_size": transition_dict.get("package_bytes"),
                                "confirmed_at": None,
                                "established_by": "adoption",
                                "adopted_at": now,
                            }
                        )
                    scope.pop("last_failure", None)
                else:
                    # Untrusted adoption is not a coverage proof; isolate any
                    # previous K for this generation.
                    scope["last_failure"] = {
                        "at": now,
                        "code": "CONTINUITY_ADOPTION_UNVERIFIED",
                        "stage": "restore",
                    }
            self._write_under_lock(state)

    def _trusted_adoption(
        self,
        state: dict[str, Any],
        transition: dict[str, Any],
        context: dict[str, Any],
    ) -> bool:
        if not bool(context.get("trusted")):
            return False
        kind = context.get("kind")
        if kind not in REMOTE_KINDS:
            return False
        if (state.get("config_transitions") or {}).get(kind) is not None:
            return False
        if not isinstance(context.get("target"), str) or not context["target"]:
            return False
        if (
            not isinstance(context.get("config_generation"), str)
            or not context["config_generation"]
        ):
            return False
        if (
            context.get("package_sha256") != transition.get("package_sha256")
            or context.get("package_size") != transition.get("package_bytes")
            or context.get("snapshot_id") != transition.get("snapshot_id")
        ):
            return False
        configured = (state.get("configs") or {}).get(kind)
        if isinstance(configured, dict):
            if (
                configured.get("generation") != context.get("config_generation")
                or configured.get("target") != context.get("target")
            ):
                return False
        return True

    def _latest_upload_for_target(
        self,
        state: dict[str, Any],
        transition: dict[str, Any],
        context: dict[str, Any],
        *,
        exclude_generation: str,
    ) -> dict[str, Any] | None:
        kind = context.get("kind")
        target = context.get("target")
        config_generation = context.get("config_generation")
        if (
            kind not in REMOTE_KINDS
            or not isinstance(target, str)
            or not isinstance(config_generation, str)
        ):
            return None
        latest = None
        for scope in (state.get("scopes") or {}).values():
            if not isinstance(scope, dict):
                continue
            if (
                scope.get("target_kind") != kind
                or scope.get("target") != target
                or scope.get("config_generation") != config_generation
                or scope.get("generation") == exclude_generation
            ):
                continue
            upload = scope.get("last_confirmed_upload")
            if not isinstance(upload, dict):
                continue
            if latest is None or str(upload.get("at") or "") > str(
                latest.get("at") or ""
            ):
                latest = upload
        return _copy(latest) if latest is not None else None

    # -- safe public status ----------------------------------------------
    def _empty_status(self, *, reason: str | None = None) -> dict[str, Any]:
        return {
            "available": True,
            "state": "unknown" if reason else "empty",
            "local_change_seq": None,
            "covered_change_seq": None,
            "has_unuploaded_changes": None,
            "confirmed_upload_at": None,
            "adopted_at": None,
            "upload_unknown": reason is not None,
            "uploading": False,
            "restore_pending": False,
            "config_pending": False,
            "last_local_backup_at": None,
            "last_plan_success_at": None,
            "last_failure": None,
            "reasons": [reason] if reason else [],
        }

    def status(
        self,
        *,
        current_n: int | None = None,
        targets: list[dict[str, str]] | None = None,
        active_operation_ids: set[str] | list[str] | None = None,
        target_issue: str | None = None,
        archive_issue: str | None = None,
        resource_issue: str | None = None,
        history_kind: str | None = None,
        fallback_to_latest: bool = True,
        current_profile_id: str | None = None,
    ) -> dict[str, Any]:
        ledger_missing = False
        try:
            with CONTINUITY_STORE_LOCK:
                state = self._load_under_lock(create=False)
                ledger_missing = not self.path.is_file()
        except ContinuityStoreError as exc:
            result = self._empty_status(reason=exc.code)
            result["state"] = "ledger_corrupt"
            result["local_change_seq"] = (
                current_n if type(current_n) is int else None
            )
            result["reasons"] = ["CONTINUITY_LEDGER_CORRUPT"]
            return result
        status = self._empty_status()
        local_n = (
            current_n if type(current_n) is int and current_n >= 0 else None
        )
        status["local_change_seq"] = local_n
        local_success = state.get("last_local_success")
        if isinstance(local_success, dict) and isinstance(local_success.get("at"), str):
            status["last_local_backup_at"] = local_success["at"]
        plan_success = state.get("plan_success")
        if isinstance(plan_success, dict) and isinstance(plan_success.get("at"), str):
            status["last_plan_success_at"] = plan_success["at"]
        root_failure = state.get("last_failure")
        if isinstance(root_failure, dict):
            status["last_failure"] = {
                "at": root_failure.get("at"),
                "code": root_failure.get("code"),
            }
        if ledger_missing:
            status["state"] = (
                "unknown"
                if not (type(local_n) is int and local_n >= 0)
                else "uncovered"
            )
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = (
                True if type(local_n) is int and local_n > 0 else None
            )
            status["reasons"] = ["CONTINUITY_LEDGER_MISSING"]
            if archive_issue:
                status["upload_unknown"] = True
                status["reasons"] = [archive_issue]
            elif target_issue:
                status["state"] = (
                    "unconfigured"
                    if target_issue == "CONTINUITY_TARGET_UNCONFIGURED"
                    else "unknown"
                )
                status["upload_unknown"] = (
                    target_issue != "CONTINUITY_TARGET_UNCONFIGURED"
                )
                status["reasons"] = [target_issue]
            return status
        restore_pending = state.get("restore") is not None
        config_pending = bool(state.get("config_transitions"))
        status["restore_pending"] = restore_pending
        status["config_pending"] = config_pending
        if restore_pending:
            status["state"] = "restore_pending"
            status["upload_unknown"] = True
            status["reasons"] = ["CONTINUITY_RESTORE_PENDING"]
            return status
        if config_pending:
            status["state"] = "config_pending"
            status["upload_unknown"] = True
            status["reasons"] = ["CONTINUITY_CONFIG_PENDING"]
            return status

        def latest_history_scope() -> dict[str, Any] | None:
            candidates = [
                scope
                for scope in (state.get("scopes") or {}).values()
                if isinstance(scope, dict)
                and scope.get("generation") == state.get("generation")
                and scope.get("profile_id") == state.get("profile_id")
                and (
                    history_kind is None
                    or scope.get("target_kind") == history_kind
                )
            ]
            if not candidates:
                return None
            candidates.sort(key=lambda item: str(item.get("updated_at") or ""))
            return candidates[-1]

        def apply_scope_history(scope: dict[str, Any] | None) -> None:
            if not isinstance(scope, dict):
                return
            upload = scope.get("last_confirmed_upload")
            if isinstance(upload, dict) and isinstance(upload.get("at"), str):
                status["confirmed_upload_at"] = upload["at"]
            adoption = scope.get("last_adoption")
            if isinstance(adoption, dict) and isinstance(adoption.get("at"), str):
                status["adopted_at"] = adoption["at"]
            failure = scope.get("last_failure")
            if isinstance(failure, dict):
                status["last_failure"] = {
                    "at": failure.get("at"),
                    "code": failure.get("code"),
                }

        if current_profile_id is not None and (
            state.get("profile_id") != current_profile_id
        ):
            apply_scope_history(latest_history_scope())
            status["state"] = "unknown"
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = (
                True if type(local_n) is int and local_n > 0 else None
            )
            status["upload_unknown"] = True
            status["reasons"] = ["CONTINUITY_ARCHIVE_CHANGED"]
            return status
        if archive_issue:
            apply_scope_history(latest_history_scope())
            status["state"] = "unknown"
            status["local_change_seq"] = None
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = None
            status["upload_unknown"] = True
            status["reasons"] = [str(archive_issue)]
            return status

        if target_issue:
            apply_scope_history(latest_history_scope())
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = (
                True if type(local_n) is int and local_n > 0 else None
            )
            if target_issue == "CONTINUITY_TARGET_UNCONFIGURED":
                status["state"] = "unconfigured"
                status["upload_unknown"] = False
            else:
                status["state"] = "unknown"
                status["upload_unknown"] = True
            status["reasons"] = [str(target_issue)]
            return status

        selected_target = None
        for candidate in targets or []:
            if not isinstance(candidate, dict):
                continue
            kind = candidate.get("kind")
            if kind not in REMOTE_KINDS:
                continue
            if not (
                isinstance(candidate.get("target"), str)
                and candidate["target"]
                and isinstance(candidate.get("config_generation"), str)
                and candidate["config_generation"]
            ):
                continue
            if kind == "webdav":
                selected_target = candidate
                break
            if selected_target is None:
                selected_target = candidate
        if selected_target is None:
            if not fallback_to_latest:
                apply_scope_history(latest_history_scope())
                status["state"] = "unconfigured"
                status["covered_change_seq"] = None
                status["has_unuploaded_changes"] = (
                    True if type(local_n) is int and local_n > 0 else None
                )
                status["reasons"] = ["CONTINUITY_TARGET_UNCONFIGURED"]
                return status
            scopes = [
                scope
                for scope in (state.get("scopes") or {}).values()
                if isinstance(scope, dict)
                and scope.get("generation") == state.get("generation")
                and scope.get("profile_id") == state.get("profile_id")
            ]
            if not scopes:
                status["state"] = "unconfigured" if local_n is None else "unknown"
                return status
            # No configured target supplied: report only the most recent fact.
            scopes.sort(key=lambda item: str(item.get("updated_at") or ""))
            scope = scopes[-1]
            scope_key = scope.get("scope_key")
        else:
            scope_key = _scope_key(
                state["device_id"],
                state["generation"],
                state.get("profile_id"),
                selected_target["kind"],
                selected_target["target"],
                selected_target["config_generation"],
            )
            scope = (state.get("scopes") or {}).get(scope_key)
        active_ids = (
            {str(value) for value in active_operation_ids}
            if active_operation_ids is not None
            else set()
        )
        scope_ops = [
            op
            for op in (state.get("operations") or {}).values()
            if isinstance(op, dict)
            and scope_key is not None
            and op.get("scope_key") == scope_key
            and op.get("stage") in ("uploading", "pending_result")
        ]
        uploading = any(
            op.get("stage") == "uploading"
            and str(op.get("operation_id") or "") in active_ids
            for op in scope_ops
        )
        # A persisted "uploading" stage without a live host operation (cold
        # open after crash, ledger write failure, or lost answer) is an
        # unknown result, never a completed upload.
        unknown = any(
            op.get("stage") == "pending_result"
            or (
                op.get("stage") == "uploading"
                and str(op.get("operation_id") or "") not in active_ids
            )
            for op in scope_ops
        )
        status["uploading"] = uploading
        status["upload_unknown"] = unknown
        if not isinstance(scope, dict):
            if resource_issue:
                status["state"] = "unknown"
                status["upload_unknown"] = True
                status["covered_change_seq"] = None
                status["has_unuploaded_changes"] = (
                    True if type(local_n) is int and local_n > 0 else None
                )
                status["reasons"] = [str(resource_issue)]
                return status
            status["state"] = (
                "unknown"
                if unknown or not (type(local_n) is int and local_n >= 0)
                else "uncovered"
            )
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = (
                True if type(local_n) is int and local_n > 0 else None
            )
            if unknown:
                status["reasons"] = ["UPLOAD_RESULT_UNKNOWN"]
            return status
        apply_scope_history(scope)
        failure = scope.get("last_failure")
        if resource_issue:
            status["state"] = "unknown"
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = (
                True if type(local_n) is int and local_n > 0 else None
            )
            status["upload_unknown"] = True
            status["reasons"] = [str(resource_issue)]
            return status
        coverage = scope.get("coverage") or {}
        k = coverage.get("k")
        adoption_unverified = (
            isinstance(failure, dict)
            and failure.get("code") == "CONTINUITY_ADOPTION_UNVERIFIED"
        )
        if type(k) is not int:
            if adoption_unverified:
                status["state"] = "unknown"
                status["upload_unknown"] = True
                status["covered_change_seq"] = None
                status["has_unuploaded_changes"] = (
                    True if type(local_n) is int and local_n > 0 else None
                )
                status["reasons"] = ["CONTINUITY_ADOPTION_UNVERIFIED"]
                return status
            status["state"] = "unknown" if unknown else "uncovered"
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = (
                True if type(local_n) is int and local_n > 0 else None
            )
            if unknown:
                status["reasons"] = ["UPLOAD_RESULT_UNKNOWN"]
            return status
        if type(local_n) is not int:
            status["state"] = "unknown"
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = None
            status["upload_unknown"] = True
            status["reasons"] = ["COVERAGE_CURRENT_N_UNKNOWN"]
            return status
        if k > local_n:
            status["state"] = "unknown"
            status["covered_change_seq"] = None
            status["has_unuploaded_changes"] = None
            status["upload_unknown"] = True
            status["reasons"] = ["COVERAGE_AHEAD_OF_LOCAL"]
            return status
        status["covered_change_seq"] = k
        status["has_unuploaded_changes"] = local_n > k
        status["state"] = (
            "unknown" if unknown else ("unuploaded" if local_n > k else "covered")
        )
        if unknown:
            status["reasons"] = ["UPLOAD_RESULT_UNKNOWN"]
        return status


class UnavailableContinuityStore:
    """Fail-closed ledger placeholder when construction itself fails.

    Formal remote backups must never silently bypass accounting because the
    ledger could not be constructed.  Local backups and old-chain restores do
    not require this object's methods and remain usable.
    """

    unavailable = True

    def __init__(
        self,
        credential_root: str | Path | None = None,
        *,
        code: str = "CONTINUITY_LEDGER_UNAVAILABLE",
        message: str = "本机接续账本不可用，远程备份已停用",
    ):
        if credential_root is not None:
            try:
                root = Path(credential_root)
            except Exception:  # noqa: BLE001 - placeholder has no usable root
                root = None
        else:
            root = None
        self.credential_root = root
        self.store_dir = (
            root / STORE_DIR_NAME if root is not None else Path(STORE_DIR_NAME)
        )
        self.path = self.store_dir / LEDGER_FILE_NAME
        self.code = str(code or "CONTINUITY_LEDGER_UNAVAILABLE")
        self.message = str(message or "本机接续账本不可用")

    def status(self, **_kwargs: Any) -> dict[str, Any]:
        return {
            "available": True,
            "state": "ledger_unavailable",
            "local_change_seq": None,
            "covered_change_seq": None,
            "has_unuploaded_changes": None,
            "confirmed_upload_at": None,
            "adopted_at": None,
            "upload_unknown": True,
            "uploading": False,
            "restore_pending": False,
            "config_pending": False,
            "last_local_backup_at": None,
            "last_plan_success_at": None,
            "last_failure": None,
            "reasons": [self.code],
        }

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def refuse(*_args: Any, **_kwargs: Any):
            raise ContinuityStoreError(self.code, self.message)

        return refuse


__all__ = [
    "CONTINUITY_STORE_LOCK",
    "ContinuityStore",
    "ContinuityStoreError",
    "LEDGER_FILE_NAME",
    "LEDGER_VERSION",
    "MAX_LEDGER_BYTES",
    "MAX_OPERATIONS",
    "MAX_SCOPES",
    "REMOTE_KINDS",
    "STORE_DIR_NAME",
    "UnavailableContinuityStore",
    "target_key",
]
