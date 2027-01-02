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
import os
import re
import secrets
import threading
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STORE_DIR_NAME = "continuity-store"
LEDGER_FILE_NAME = "continuity.json"
LEDGER_VERSION = 2
LEGACY_LEDGER_VERSION = 1
V1_BACKUP_FILE_NAME = "continuity.v1.json"
MAX_LEDGER_BYTES = 2 * 1024 * 1024
MAX_OPERATIONS = 128
MAX_SCOPES = 128
CONTINUITY_STORE_LOCK = threading.RLock()
_PROCESS_MUTEXES: dict[str, tuple[int, int]] = {}
_DESCRIPTOR_STATES = ("pending", "complete", "failed", "legacy")
_SOURCE_STATES = ("unknown", "root", "parent")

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


def _operation_unresolved(op: object) -> bool:
    if not isinstance(op, dict):
        return False
    if op.get("stage") in (
        "intent",
        "frozen",
        "uploading",
        "pending_result",
    ):
        return True
    if op.get("possibly_sent") and not op.get("package_verified"):
        return True
    if op.get("descriptor_required") and op.get("descriptor_state") in (
        "pending",
        "failed",
    ):
        return True
    if op.get("package_verified") and op.get("descriptor_state") in (
        "pending",
        "failed",
    ):
        return True
    if (
        op.get("package_verified")
        and op.get("descriptor_required")
        and op.get("relation_state") in (None, "pending")
    ):
        return True
    return False


def is_operation_unresolved(op: object) -> bool:
    """Public helper for the host's pending-publication guard."""
    return _operation_unresolved(op)


def _empty_coverage() -> dict[str, Any]:
    return {
        "k": None,
        "snapshot_id": None,
        "package_sha256": None,
        "package_size": None,
        "confirmed_at": None,
        "established_by": None,
        "adopted_at": None,
    }


def _legacy_upload_attributable(
    scope: dict[str, Any],
    upload: object,
    *,
    state: dict[str, Any] | None = None,
    scope_key: str | None = None,
) -> bool:
    """Return True only when a pre-WD4 upload belongs to this generation.

    A restored generation copies the previous generation's
    ``last_confirmed_upload`` for WD1 compatibility.  Migrating that value
    into ``latest_confirmed_upload`` without a current-generation proof is
    how the old 09:00 time reappeared in a fresh scope.  Explicit attribution
    is accepted; otherwise an operation in this exact scope must match the
    upload's snapshot, package, sequence and confirmation time.  Missing
    proof (including any copied record with an adoption but no matching
    current-generation operation) stays blank.
    """
    if not isinstance(upload, dict):
        return False
    for key in ("device_id", "generation", "profile_id"):
        if key in upload:
            if upload.get(key) != scope.get(key):
                return False
    if all(
        isinstance(upload.get(key), str) and upload.get(key)
        for key in ("device_id", "generation", "profile_id")
    ):
        return True
    upload_at = upload.get("at")
    if not isinstance(state, dict) or not isinstance(scope_key, str):
        return False
    operations = state.get("operations")
    if not isinstance(operations, dict):
        return False
    for op in operations.values():
        if not isinstance(op, dict):
            continue
        if op.get("scope_key") != scope_key:
            continue
        if (
            op.get("device_id") != scope.get("device_id")
            or op.get("generation") != scope.get("generation")
            or op.get("profile_id") != scope.get("profile_id")
        ):
            continue
        if op.get("stage") != "confirmed":
            continue
        if op.get("package_verified") is not True:
            continue
        if (
            op.get("snapshot_id") != upload.get("snapshot_id")
            or op.get("package_sha256") != upload.get("package_sha256")
            or op.get("n") != upload.get("n")
        ):
            continue
        if (
            not isinstance(op.get("confirmed_at"), str)
            or op.get("confirmed_at") != upload_at
        ):
            continue
        return True
    return False


def _ensure_scope_v2_fields(
    scope: dict[str, Any],
    *,
    state: dict[str, Any] | None = None,
    scope_key: str | None = None,
) -> None:
    scope.setdefault("coverage", _empty_coverage())
    scope.setdefault("last_confirmed_upload", None)
    if "latest_confirmed_upload" not in scope:
        # Pre-WD4 ledgers only had the K-coupled record.  Migrate it only
        # when this exact generation can prove attribution; otherwise the
        # new/restored generation's latest confirmed upload stays blank.
        legacy_upload = scope.get("last_confirmed_upload")
        if _legacy_upload_attributable(
            scope, legacy_upload, state=state, scope_key=scope_key
        ):
            latest = _copy(legacy_upload)
            latest["trigger"] = None
            latest["start_seq"] = None
            scope["latest_confirmed_upload"] = latest
        else:
            scope["latest_confirmed_upload"] = None
    scope.setdefault("last_adoption", None)
    scope.setdefault("last_failure", None)
    scope.setdefault("verified_packages", {})
    scope.setdefault("relation", None)
    scope.setdefault("inherited_point", None)
    scope.setdefault("base", None)
    scope.setdefault("branches", [])
    scope.setdefault("choice", None)
    scope.setdefault("seen_branches", [])
    scope.setdefault("own_published", [])
    scope.setdefault("manual_origin", None)
    scope.setdefault("target_consent", None)
    scope.setdefault("device_alias", None)
    if not isinstance(scope.get("verified_packages"), dict):
        scope["verified_packages"] = {}
    if not isinstance(scope.get("seen_branches"), list):
        scope["seen_branches"] = []
    if not isinstance(scope.get("branches"), list):
        scope["branches"] = []
    if not isinstance(scope.get("own_published"), list):
        scope["own_published"] = []


def _empty_scope(
    *,
    scope_key: str,
    device_id: str,
    generation: str,
    profile_id: str | None,
    kind: str,
    target: str,
    config_generation: str,
    now: str,
) -> dict[str, Any]:
    scope = {
        "scope_key": scope_key,
        "device_id": device_id,
        "generation": generation,
        "profile_id": profile_id,
        "target_kind": kind,
        "target": target,
        "config_generation": config_generation,
        "coverage": _empty_coverage(),
        "last_confirmed_upload": None,
        "latest_confirmed_upload": None,
        "last_adoption": None,
        "last_failure": None,
        "created_at": now,
        "updated_at": now,
    }
    _ensure_scope_v2_fields(scope)
    return scope


def _normalize_source(
    source: object,
    *,
    snapshot_id: str | None = None,
    family_id: str | None = None,
    change_seq: int | None = None,
    parent_snapshot_id: str | None = None,
    parent_package_sha256: str | None = None,
) -> dict[str, Any]:
    if source is None:
        source = {}
    if isinstance(source, str):
        state = source
        values: dict[str, Any] = {"state": state}
    elif isinstance(source, dict):
        allowed = {
            "state",
            "snapshot_id",
            "family_id",
            "change_seq",
            "parent_snapshot_id",
            "parent_package_sha256",
        }
        if set(source) - allowed:
            raise ContinuityStoreError(
                "CONTINUITY_SOURCE_INVALID", "快照来源声明字段不合法"
            )
        values = _copy(source)
        state = values.get("state", "unknown")
    else:
        raise ContinuityStoreError(
            "CONTINUITY_SOURCE_INVALID", "快照来源声明类型不合法"
        )
    if state not in _SOURCE_STATES:
        raise ContinuityStoreError(
            "CONTINUITY_SOURCE_INVALID", "快照来源类型不合法"
        )
    if snapshot_id is not None:
        if values.get("snapshot_id") not in (None, snapshot_id):
            raise ContinuityStoreError(
                "CONTINUITY_SOURCE_INVALID", "快照来源标识与原操作不符"
            )
        values["snapshot_id"] = snapshot_id
    if family_id is not None:
        if values.get("family_id") not in (None, family_id):
            raise ContinuityStoreError(
                "CONTINUITY_SOURCE_INVALID", "快照来源档案与作用域不符"
            )
        values["family_id"] = family_id
    if change_seq is not None:
        if values.get("change_seq") not in (None, change_seq):
            raise ContinuityStoreError(
                "CONTINUITY_SOURCE_INVALID", "快照来源序号与原操作不符"
            )
        values["change_seq"] = change_seq
    if parent_snapshot_id is not None and values.get("parent_snapshot_id") is None:
        values["parent_snapshot_id"] = parent_snapshot_id
    if parent_package_sha256 is not None and values.get("parent_package_sha256") is None:
        values["parent_package_sha256"] = parent_package_sha256
    snapshot_value = values.get("snapshot_id")
    family_value = values.get("family_id")
    seq_value = values.get("change_seq")
    parent_id = values.get("parent_snapshot_id")
    parent_sha = values.get("parent_package_sha256")
    if snapshot_value is not None and (
        not isinstance(snapshot_value, str)
        or len(snapshot_value) != 32
        or any(c not in "0123456789abcdef" for c in snapshot_value)
    ):
        raise ContinuityStoreError(
            "CONTINUITY_SOURCE_INVALID", "快照标识不合法"
        )
    if family_value is not None and (
        not isinstance(family_value, str) or not 16 <= len(family_value) <= 64
    ):
        raise ContinuityStoreError(
            "CONTINUITY_SOURCE_INVALID", "快照档案标识不合法"
        )
    if seq_value is not None and (
        type(seq_value) is not int or seq_value < 0
    ):
        raise ContinuityStoreError(
            "CONTINUITY_SOURCE_INVALID", "快照序号不合法"
        )
    if state == "parent":
        if not (
            isinstance(parent_id, str)
            and len(parent_id) == 32
            and all(c in "0123456789abcdef" for c in parent_id)
            and isinstance(parent_sha, str)
            and len(parent_sha) == 64
            and all(c in "0123456789abcdef" for c in parent_sha)
            and parent_id != snapshot_value
        ):
            raise ContinuityStoreError(
                "CONTINUITY_SOURCE_INVALID", "快照父点声明不合法"
            )
    elif parent_id is not None or parent_sha is not None:
        raise ContinuityStoreError(
            "CONTINUITY_SOURCE_INVALID", "无父快照不得携带父点"
        )
    return {
        "state": state,
        "snapshot_id": snapshot_value,
        "family_id": family_value,
        "change_seq": seq_value,
        "parent_snapshot_id": parent_id,
        "parent_package_sha256": parent_sha,
    }


def _ensure_operation_v2_fields(
    op: dict[str, Any], *, legacy: bool = False
) -> None:
    stage = op.get("stage")
    source = op.get("source")
    try:
        normalized = _normalize_source(
            source,
            snapshot_id=op.get("snapshot_id")
            if isinstance(op.get("snapshot_id"), str)
            else None,
            family_id=op.get("profile_id")
            if isinstance(op.get("profile_id"), str)
            else None,
            change_seq=op.get("n") if type(op.get("n")) is int else None,
        )
    except ContinuityStoreError:
        normalized = {
            "state": "unknown",
            "snapshot_id": op.get("snapshot_id")
            if isinstance(op.get("snapshot_id"), str)
            else None,
            "family_id": op.get("profile_id")
            if isinstance(op.get("profile_id"), str)
            else None,
            "change_seq": op.get("n") if type(op.get("n")) is int else None,
            "parent_snapshot_id": None,
            "parent_package_sha256": None,
        }
    if op.get("source") is None or op.get("source") != normalized:
        op["source"] = normalized
    op.setdefault("host_id", None)
    op.setdefault("check_id", None)
    if legacy:
        op["legacy_v1"] = True
        upload_started = (
            isinstance(op.get("upload_started_at"), str)
            and bool(op.get("upload_started_at"))
        )
        conservative_sent = stage in (
            "uploading",
            "pending_result",
            "confirmed",
        ) or (
            upload_started
            and stage in ("stale", "superseded", "failed", "canceled")
        )
        if "possibly_sent" not in op:
            op["possibly_sent"] = conservative_sent
        if "transport_accepted" not in op:
            op["transport_accepted"] = conservative_sent
    if "possibly_sent" not in op:
        op["possibly_sent"] = stage in (
            "uploading",
            "pending_result",
            "confirmed",
            "superseded",
        )
    if "transport_accepted" not in op:
        op["transport_accepted"] = stage in (
            "uploading",
            "pending_result",
            "confirmed",
            "superseded",
        )
    if "package_verified" not in op:
        op["package_verified"] = stage == "confirmed"
    if "descriptor_required" not in op:
        op["descriptor_required"] = False
    if "descriptor_state" not in op or op.get("descriptor_state") not in _DESCRIPTOR_STATES:
        op["descriptor_state"] = (
            "legacy" if legacy else ("pending" if op["descriptor_required"] else None)
        )
    if op["descriptor_state"] is None and op["descriptor_required"]:
        op["descriptor_state"] = "pending"
    op.setdefault("descriptor_name", None)
    op.setdefault("descriptor_sha256", None)
    op.setdefault("descriptor_error", None)
    op.setdefault("relation_state", "pending" if op.get("package_verified") else None)
    op.setdefault("accepted_at", None)
    op.setdefault("verified_at", op.get("confirmed_at") if op.get("package_verified") else None)
    op.setdefault("settled_at", op.get("confirmed_at") if op.get("package_verified") else None)


def _prune_state(
    state: dict[str, Any],
    *,
    max_operations: int = MAX_OPERATIONS,
    max_scopes: int = MAX_SCOPES,
) -> None:
    """Bound device-ledger growth without dropping unresolved operations.

    Confirmed/terminal operation history and old scopes are retained up to a
    bounded window; unresolved operations, including descriptor-pending
    operations and possibly-sent facts, are always kept for reconciliation.
    Current-generation scopes and scopes referenced by retained unresolved
    operations are retained first so coverage/history stays intact.
    """
    operations = state.get("operations")
    if isinstance(operations, dict) and len(operations) > max_operations:
        unresolved = {
            key
            for key, value in operations.items()
            if _operation_unresolved(value)
        }
        terminal = [key for key in operations if key not in unresolved]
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
        active_scope_keys = {
            str(value.get("scope_key"))
            for value in (state.get("operations") or {}).values()
            if isinstance(value, dict)
            and _operation_unresolved(value)
            and isinstance(value.get("scope_key"), str)
        }
        current = [
            key
            for key, value in scopes.items()
            if isinstance(value, dict)
            and (
                key in active_scope_keys
                or (
                    value.get("generation") == state.get("generation")
                    and value.get("profile_id") == state.get("profile_id")
                )
            )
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


_MUTEX_KERNEL = None


def _mutex_kernel():
    global _MUTEX_KERNEL
    if _MUTEX_KERNEL is None:
        import ctypes
        from ctypes import wintypes as wtypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = wtypes.HANDLE
        kernel.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wtypes.BOOL,
            wtypes.LPCWSTR,
        ]
        kernel.WaitForSingleObject.restype = wtypes.DWORD
        kernel.WaitForSingleObject.argtypes = [wtypes.HANDLE, wtypes.DWORD]
        kernel.ReleaseMutex.restype = wtypes.BOOL
        kernel.ReleaseMutex.argtypes = [wtypes.HANDLE]
        kernel.CloseHandle.restype = wtypes.BOOL
        kernel.CloseHandle.argtypes = [wtypes.HANDLE]
        _MUTEX_KERNEL = kernel
    return _MUTEX_KERNEL


def _ledger_mutex_name(credential_root: Path) -> str:
    normalized = os.path.normcase(os.path.abspath(str(credential_root)))
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:48]
    return f"Local\\KGMContinuityStore-{digest}"


@contextmanager
def _ledger_process_lock(credential_root: Path):
    """Serialize all ledger reads/writes across threads and processes."""
    with CONTINUITY_STORE_LOCK:
        name = _ledger_mutex_name(credential_root)
        existing = _PROCESS_MUTEXES.get(name)
        if existing is not None:
            _PROCESS_MUTEXES[name] = (existing[0], existing[1] + 1)
            try:
                yield
            finally:
                handle, depth = _PROCESS_MUTEXES[name]
                if depth <= 1:
                    _PROCESS_MUTEXES.pop(name, None)
                else:
                    _PROCESS_MUTEXES[name] = (handle, depth - 1)
            return
        kernel = _mutex_kernel()
        handle = kernel.CreateMutexW(None, False, name)
        if not handle:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_UNAVAILABLE",
                "无法建立本机接续账本跨进程锁",
            )
        wait = kernel.WaitForSingleObject(handle, 0xFFFFFFFF)
        if wait not in (0, 0x80):  # WAIT_OBJECT_0 / WAIT_ABANDONED
            kernel.CloseHandle(handle)
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_UNAVAILABLE",
                "无法取得本机接续账本跨进程锁",
            )
        _PROCESS_MUTEXES[name] = (handle, 1)
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
            _PROCESS_MUTEXES.pop(name, None)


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
        self.backup_v1_path = self.store_dir / V1_BACKUP_FILE_NAME
        self._clock = clock

    def _now(self) -> str:
        return _utc_text(self._clock() if callable(self._clock) else None)

    def _locked(self):
        return _ledger_process_lock(self.credential_root)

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
            "next_operation_seq": 0,
            "checksum": "",
        }

    def _read_restricted_bytes(self, path: Path, label: str) -> bytes | None:
        from app.local import credentials

        try:
            attributes = credentials._raw_attributes(path)
        except Exception as exc:  # noqa: BLE001 - unverifiable is a refusal
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_UNAVAILABLE", f"{label}不可读取"
            ) from exc
        if attributes is None:
            return None
        try:
            owner_sid = credentials._validate_raw_aliases(path)
            root_handle = credentials._open_managed_dir(
                self.credential_root, owner_sid
            )
            try:
                dir_handle = credentials._open_managed_dir(
                    self.store_dir, owner_sid
                )
                try:
                    handle = credentials._open_verified_file(
                        path, owner_sid, label
                    )
                    try:
                        raw = credentials._read_file_bounded(
                            handle, label, max_bytes=MAX_LEDGER_BYTES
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
                "CONTINUITY_LEDGER_CORRUPT", f"{label}不可读取或已损坏"
            ) from exc
        if len(raw) > MAX_LEDGER_BYTES:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", f"{label}超过大小上限"
            )
        return raw

    def _read_file(self) -> bytes | None:
        return self._read_restricted_bytes(self.path, "接续账本")

    @staticmethod
    @staticmethod
    def _parse_ledger_json(raw: bytes) -> dict[str, Any]:
        class _DuplicateKey(ValueError):
            pass

        def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise _DuplicateKey()
                result[key] = value
            return result

        try:
            data = json.loads(
                raw.decode("utf-8"), object_pairs_hook=_pairs
            )
        except (_DuplicateKey, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本格式损坏"
            ) from exc
        if not isinstance(data, dict):
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本结构不合法"
            )
        return data

    @classmethod
    def _validate_ledger_data(
        cls, raw: bytes, *, expected_version: int
    ) -> dict[str, Any]:
        data = cls._parse_ledger_json(raw)
        if (
            type(data.get("version")) is not int
            or data.get("version") != expected_version
        ):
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
        for key in ("restore", "plan_success", "last_local_success"):
            if data.get(key) is not None and not isinstance(data.get(key), dict):
                raise ContinuityStoreError(
                    "CONTINUITY_LEDGER_CORRUPT", "本机接续账本状态字段不合法"
                )
        for key, value in data["operations"].items():
            if not isinstance(key, str) or not isinstance(value, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_LEDGER_CORRUPT", "本机接续账本操作字段不合法"
                )
        for key, value in data["scopes"].items():
            if not isinstance(key, str) or not isinstance(value, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_LEDGER_CORRUPT", "本机接续账本作用域字段不合法"
                )
        return data

    def _validate_v1_history(self) -> None:
        raw = self._read_restricted_bytes(
            self.backup_v1_path, "历史接续账本"
        )
        if raw is None:
            return
        try:
            self._validate_ledger_data(raw, expected_version=LEGACY_LEDGER_VERSION)
        except ContinuityStoreError as exc:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_HISTORY_INVALID",
                "历史接续账本校验异常，账本已停用",
            ) from exc

    @staticmethod
    def _upgrade_v1_state(data: dict[str, Any]) -> dict[str, Any]:
        state = _copy(data)
        state["version"] = LEDGER_VERSION
        for op in state["operations"].values():
            _ensure_operation_v2_fields(op, legacy=True)
        for key, scope in state["scopes"].items():
            _ensure_scope_v2_fields(scope, state=state, scope_key=key)
        state.setdefault("observed_n", None)
        state.setdefault("last_restore_completed", None)
        state.setdefault("last_failure", None)
        state.setdefault("next_operation_seq", 0)
        return state

    def _migrate_v1_locked(
        self, raw: bytes, data: dict[str, Any]
    ) -> dict[str, Any]:
        from backup_chain import write_private_json

        backup_raw = self._read_restricted_bytes(
            self.backup_v1_path, "历史接续账本"
        )
        if backup_raw is not None:
            if backup_raw != raw:
                raise ContinuityStoreError(
                    "CONTINUITY_LEDGER_MIGRATION_CONFLICT",
                    "历史接续账本备份与当前旧账不一致，已停用",
                )
        else:
            try:
                write_private_json(
                    self.backup_v1_path,
                    self.store_dir,
                    self.credential_root,
                    raw,
                    reissue=False,
                )
            except Exception as exc:  # noqa: BLE001 - backup write refusal
                raise ContinuityStoreError(
                    "CONTINUITY_LEDGER_WRITE_FAILED",
                    "无法保存历史接续账本原字节副本",
                ) from exc
            saved = self._read_restricted_bytes(
                self.backup_v1_path, "历史接续账本"
            )
            if saved != raw:
                raise ContinuityStoreError(
                    "CONTINUITY_LEDGER_WRITE_FAILED",
                    "历史接续账本原字节副本读回不一致",
                )
        state = self._upgrade_v1_state(data)
        self._write_under_lock(state)
        return state

    def _load_under_lock(
        self, *, create: bool, read_only: bool = False
    ) -> dict[str, Any]:
        raw = self._read_file()
        if raw is None:
            if not create or read_only:
                return self._new_state()
            state = self._new_state()
            self._write_under_lock(state)
            return state
        header = self._parse_ledger_json(raw)
        version = header.get("version")
        if type(version) is not int:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本版本类型不合法"
            )
        if version == LEGACY_LEDGER_VERSION:
            v1 = self._validate_ledger_data(
                raw, expected_version=LEGACY_LEDGER_VERSION
            )
            if read_only:
                history = self._read_restricted_bytes(
                    self.backup_v1_path, "历史接续账本"
                )
                if history is not None and history != raw:
                    raise ContinuityStoreError(
                        "CONTINUITY_LEDGER_MIGRATION_CONFLICT",
                        "历史接续账本备份与当前旧账不一致，已停用",
                    )
                return self._upgrade_v1_state(v1)
            return self._migrate_v1_locked(raw, v1)
        if version != LEDGER_VERSION:
            raise ContinuityStoreError(
                "CONTINUITY_LEDGER_CORRUPT", "本机接续账本版本或结构不合法"
            )
        data = self._validate_ledger_data(
            raw, expected_version=LEDGER_VERSION
        )
        self._validate_v1_history()
        data.setdefault("observed_n", None)
        data.setdefault("last_restore_completed", None)
        data.setdefault("last_failure", None)
        data.setdefault("next_operation_seq", 0)
        for op in data["operations"].values():
            _ensure_operation_v2_fields(op)
        for key, scope in data["scopes"].items():
            _ensure_scope_v2_fields(
                scope, state=data, scope_key=key
            )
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
        with self._locked():
            return _copy(self._load_under_lock(create=True))

    def snapshot(self) -> dict[str, Any]:
        with self._locked():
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
        with self._locked():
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
        with self._locked():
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
        with self._locked():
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
        with self._locked():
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
        with self._locked():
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
        host_id: str | None = None,
        check_id: str | None = None,
        source: dict[str, Any] | str | None = None,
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
        for label, value in (("host_id", host_id), ("check_id", check_id)):
            if value is not None and (
                not isinstance(value, str) or not value or len(value) > 128
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_INVALID",
                    "操作宿主或检查标识不合法",
                )
        with self._locked():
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
            try:
                normalized_source = _normalize_source(source)
            except ContinuityStoreError:
                raise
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
                "host_id": host_id,
                "check_id": check_id,
                "source": normalized_source,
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
                "start_seq": None,
                "last_error": None,
                "proof_kind": None,
                "remote_sha256": None,
                "remote_size": None,
                "possibly_sent": False,
                "transport_accepted": False,
                "package_verified": False,
                "descriptor_required": False,
                "descriptor_state": None,
                "descriptor_name": None,
                "descriptor_sha256": None,
                "descriptor_error": None,
                "relation_state": None,
                "accepted_at": None,
                "verified_at": None,
                "settled_at": None,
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
            next_seq = state.get("next_operation_seq")
            if type(next_seq) is not int or next_seq < 0:
                next_seq = 0
            next_seq += 1
            state["next_operation_seq"] = next_seq
            record["start_seq"] = next_seq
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
        snapshot_source: dict[str, Any] | str | None = None,
        target_alias: str | None = None,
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
        with self._locked():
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
            existing_source = op.get("source")
            if snapshot_source is not None:
                source_input: Any = snapshot_source
            elif isinstance(existing_source, dict) and existing_source.get("state") in (
                "parent",
                "root",
                "unknown",
            ):
                source_input = existing_source
            else:
                source_input = {"state": "unknown"}
            explicit_source = snapshot_source is not None or (
                isinstance(existing_source, dict)
                and existing_source.get("state") in ("root", "parent")
            )
            try:
                normalized_source = _normalize_source(
                    source_input,
                    snapshot_id=snapshot_id,
                    family_id=lineage_id
                    if lineage_id is not None
                    else op.get("profile_id"),
                    change_seq=n,
                )
            except ContinuityStoreError:
                if explicit_source:
                    raise
                # Legacy local callers may use opaque non-hex operation/test
                # snapshot ids with no source evidence: keep them unknown.
                normalized_source = {
                    "state": "unknown",
                    "snapshot_id": snapshot_id,
                    "family_id": lineage_id
                    if lineage_id is not None
                    else op.get("profile_id"),
                    "change_seq": n,
                    "parent_snapshot_id": None,
                    "parent_package_sha256": None,
                }
            if target_alias is not None and (
                not isinstance(target_alias, str) or not 16 <= len(target_alias) <= 64
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_FREEZE_INVALID", "冻结目标别名不合法"
                )
            if target_alias is not None:
                op["target_alias"] = target_alias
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
                    "source": normalized_source,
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
        with self._locked():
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
            op["possibly_sent"] = True
            op["updated_at"] = now
            self._write_under_lock(state)
            return _copy(op)

    def _scope_for_fields(
        self,
        state: dict[str, Any],
        kind: str,
        target: str,
        config_generation: str,
    ) -> tuple[str, dict[str, Any]]:
        key = _scope_key(
            state["device_id"],
            state["generation"],
            state.get("profile_id"),
            kind,
            target,
            config_generation,
        )
        scopes = state.setdefault("scopes", {})
        scope = scopes.get(key)
        if not isinstance(scope, dict):
            scope = _empty_scope(
                scope_key=key,
                device_id=state["device_id"],
                generation=state["generation"],
                profile_id=state.get("profile_id"),
                kind=kind,
                target=target,
                config_generation=config_generation,
                now=self._now(),
            )
            scopes[key] = scope
        else:
            _ensure_scope_v2_fields(scope)
        return key, scope

    def _scope_for_operation(
        self, state: dict[str, Any], op: dict[str, Any]
    ) -> dict[str, Any]:
        scopes = state.setdefault("scopes", {})
        scope = scopes.get(op["scope_key"])
        if not isinstance(scope, dict):
            scope = _empty_scope(
                scope_key=op["scope_key"],
                device_id=op["device_id"],
                generation=op["generation"],
                profile_id=op.get("profile_id"),
                kind=op["category"],
                target=op["target"],
                config_generation=op["config_generation"],
                now=self._now(),
            )
            scopes[op["scope_key"]] = scope
        else:
            _ensure_scope_v2_fields(scope)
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
        with self._locked():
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

    @staticmethod
    def _valid_hex(value: object, length: int) -> bool:
        return (
            isinstance(value, str)
            and len(value) == length
            and all(char in "0123456789abcdef" for char in value)
        )

    def _operation_detail_payload(
        self, state: dict[str, Any], op: dict[str, Any]
    ) -> dict[str, Any]:
        detail = _copy(op)
        detail["scope_current"] = self._operation_in_current_scope(state, op)
        detail["frozen"] = {
            "snapshot_id": op.get("snapshot_id"),
            "n": op.get("n"),
            "package_sha256": op.get("package_sha256"),
            "package_size": op.get("package_size"),
            "target_name": op.get("target_name"),
            "manifest_created_at": op.get("manifest_created_at"),
            "source": _copy(op.get("source")),
        }
        detail["reconciliation"] = {
            "operation_id": op.get("operation_id"),
            "stage": op.get("stage"),
            "scope_current": detail["scope_current"],
            "query_name": op.get("target_name"),
            "frozen_sha256": op.get("package_sha256"),
            "frozen_size": op.get("package_size"),
            "possibly_sent": bool(op.get("possibly_sent")),
            "package_verified": bool(op.get("package_verified")),
            "descriptor_required": bool(op.get("descriptor_required")),
            "descriptor_state": op.get("descriptor_state"),
            "relation_state": op.get("relation_state"),
            "source": _copy(op.get("source")),
        }
        return detail

    def operation_detail(self, operation_id: str) -> dict[str, Any]:
        """Full safe operation fact for next-batch host reconciliation."""
        with self._locked():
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
            return self._operation_detail_payload(state, op)

    def record_upload_accepted(
        self,
        operation_id: str,
        *,
        remote_name: str,
        status: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(remote_name, str) or not remote_name:
            raise ContinuityStoreError(
                "CONTINUITY_OPERATION_INVALID", "上传受理名称不合法"
            )
        if status is not None and type(status) is not int:
            raise ContinuityStoreError(
                "CONTINUITY_OPERATION_INVALID", "上传受理状态不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_UNKNOWN", "接续操作不存在"
                )
            if _operation_unresolved(op) is False and op.get("stage") != "confirmed":
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_INVALID", "操作状态不允许记录上传受理"
                )
            now = self._now()
            op["transport_accepted"] = True
            op["possibly_sent"] = True
            op["accepted_at"] = now
            op["accepted_name"] = remote_name
            if status is not None:
                op["accepted_status"] = status
            op["updated_at"] = now
            self._write_under_lock(state)
            return self._operation_detail_payload(state, op)

    def record_package_proof(
        self,
        operation_id: str,
        *,
        remote_name: str,
        remote_size: int,
        remote_sha256: str,
        active_operation_ids: set[str] | list[str] | None = None,
        descriptor_required: bool = True,
    ) -> dict[str, Any]:
        return self.record_upload_proof(
            operation_id,
            remote_name=remote_name,
            remote_size=remote_size,
            remote_sha256=remote_sha256,
            active_operation_ids=active_operation_ids,
            descriptor_required=descriptor_required,
        )

    def record_descriptor_complete(
        self,
        operation_id: str,
        *,
        descriptor_name: str | None = None,
        descriptor_sha256: str | None = None,
    ) -> dict[str, Any]:
        if descriptor_name is not None and (
            not isinstance(descriptor_name, str) or not descriptor_name
        ):
            raise ContinuityStoreError(
                "CONTINUITY_DESCRIPTOR_INVALID", "说明名称不合法"
            )
        if descriptor_sha256 is not None and not self._valid_hex(
            descriptor_sha256, 64
        ):
            raise ContinuityStoreError(
                "CONTINUITY_DESCRIPTOR_INVALID", "说明摘要不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_UNKNOWN", "接续操作不存在"
                )
            if not op.get("package_verified"):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_INVALID",
                    "包尚未核验，不能记录说明完成",
                )
            now = self._now()
            op["descriptor_state"] = "complete"
            op["descriptor_error"] = None
            if descriptor_name is not None:
                op["descriptor_name"] = descriptor_name
            if descriptor_sha256 is not None:
                op["descriptor_sha256"] = descriptor_sha256
            if op.get("relation_state") in (None, "pending"):
                op["relation_state"] = "pending"
            op["descriptor_updated_at"] = now
            op["updated_at"] = now
            scope = self._scope_for_operation(state, op)
            scope["updated_at"] = now
            self._write_under_lock(state)
            return self._operation_detail_payload(state, op)

    def record_descriptor_failed(
        self,
        operation_id: str,
        *,
        reason_code: str,
    ) -> dict[str, Any]:
        code = str(reason_code or "WEBDAV_DESCRIPTOR_UNVERIFIED")[:80]
        with self._locked():
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_UNKNOWN", "接续操作不存在"
                )
            if not op.get("package_verified"):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_INVALID",
                    "包尚未核验，不能记录说明失败",
                )
            now = self._now()
            op["descriptor_state"] = "failed"
            op["descriptor_error"] = code
            op["relation_state"] = "pending"
            op["descriptor_updated_at"] = now
            op["updated_at"] = now
            self._write_under_lock(state)
            return self._operation_detail_payload(state, op)

    def _validate_remote_scope(self, kind: str, target: str, config: str) -> None:
        if kind not in REMOTE_KINDS:
            raise ContinuityStoreError(
                "CONTINUITY_TARGET_INVALID", "目标类型不合法"
            )
        if not isinstance(target, str) or not target:
            raise ContinuityStoreError(
                "CONTINUITY_TARGET_INVALID", "目标身份不合法"
            )
        if not isinstance(config, str) or not config:
            raise ContinuityStoreError(
                "CONTINUITY_CONFIG_INVALID", "配置代不合法"
            )

    def record_verified_package(
        self,
        kind: str,
        target: str,
        config_generation: str,
        *,
        snapshot_id: str,
        package_sha256: str,
        package_size: int,
        family_id: str,
        change_seq: int,
        created_at: str,
        source_state: str = "unknown",
        parent_snapshot_id: str | None = None,
        parent_package_sha256: str | None = None,
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        if not self._valid_hex(snapshot_id, 32):
            raise ContinuityStoreError(
                "CONTINUITY_PACKAGE_INVALID", "快照标识不合法"
            )
        if not self._valid_hex(package_sha256, 64):
            raise ContinuityStoreError(
                "CONTINUITY_PACKAGE_INVALID", "快照摘要不合法"
            )
        if type(package_size) is not int or package_size <= 0:
            raise ContinuityStoreError(
                "CONTINUITY_PACKAGE_INVALID", "快照大小不合法"
            )
        if (
            not isinstance(family_id, str)
            or not 16 <= len(family_id) <= 64
        ):
            raise ContinuityStoreError(
                "CONTINUITY_PACKAGE_INVALID", "快照档案标识不合法"
            )
        if type(change_seq) is not int or change_seq < 0:
            raise ContinuityStoreError(
                "CONTINUITY_PACKAGE_INVALID", "快照序号不合法"
            )
        if not isinstance(created_at, str) or not created_at:
            raise ContinuityStoreError(
                "CONTINUITY_PACKAGE_INVALID", "快照时间不合法"
            )
        try:
            source = _normalize_source(
                {
                    "state": source_state,
                    "snapshot_id": snapshot_id,
                    "family_id": family_id,
                    "change_seq": change_seq,
                    "parent_snapshot_id": parent_snapshot_id,
                    "parent_package_sha256": parent_package_sha256,
                }
            )
        except ContinuityStoreError as exc:
            raise ContinuityStoreError(
                "CONTINUITY_PACKAGE_INVALID", "快照来源声明不合法"
            ) from exc
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            now = self._now()
            packages = scope.setdefault("verified_packages", {})
            fact = {
                "snapshot_id": snapshot_id,
                "package_sha256": package_sha256,
                "package_size": package_size,
                "family_id": family_id,
                "change_seq": change_seq,
                "created_at": created_at,
                "source_state": source["state"],
                "parent_snapshot_id": source["parent_snapshot_id"],
                "parent_package_sha256": source["parent_package_sha256"],
                "verified_at": now,
            }
            existing = packages.get(snapshot_id)
            if isinstance(existing, dict):
                for key in (
                    "package_sha256",
                    "package_size",
                    "family_id",
                    "change_seq",
                ):
                    if existing.get(key) != fact[key]:
                        raise ContinuityStoreError(
                            "CONTINUITY_PACKAGE_CONFLICT",
                            "同一快照标识的已核内容不一致",
                        )
            packages[snapshot_id] = fact
            scope["updated_at"] = now
            self._write_under_lock(state)
            return _copy(fact)

    def record_base(
        self,
        kind: str,
        target: str,
        config_generation: str,
        *,
        snapshot_id: str,
        package_sha256: str,
        change_seq: int,
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        if not self._valid_hex(snapshot_id, 32) or not self._valid_hex(
            package_sha256, 64
        ) or type(change_seq) is not int or change_seq < 0:
            raise ContinuityStoreError(
                "CONTINUITY_BASE_INVALID", "基准点字段不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            now = self._now()
            fact = {
                "snapshot_id": snapshot_id,
                "package_sha256": package_sha256,
                "change_seq": change_seq,
                "recorded_at": now,
            }
            scope["base"] = fact
            scope["updated_at"] = now
            self._write_under_lock(state)
            return _copy(fact)

    def record_inherited_point(
        self,
        kind: str,
        target: str,
        config_generation: str,
        *,
        snapshot_id: str,
        package_sha256: str,
        change_seq: int,
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        if not self._valid_hex(snapshot_id, 32) or not self._valid_hex(
            package_sha256, 64
        ) or type(change_seq) is not int or change_seq < 0:
            raise ContinuityStoreError(
                "CONTINUITY_INHERITED_INVALID", "实际继承点字段不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            now = self._now()
            fact = {
                "snapshot_id": snapshot_id,
                "package_sha256": package_sha256,
                "change_seq": change_seq,
                "recorded_at": now,
            }
            scope["inherited_point"] = fact
            scope["updated_at"] = now
            self._write_under_lock(state)
            return _copy(fact)

    def record_relation_result(
        self,
        kind: str,
        target: str,
        config_generation: str,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        if not isinstance(result, dict):
            raise ContinuityStoreError(
                "CONTINUITY_RELATION_INVALID", "关系结果不合法"
            )
        try:
            json.dumps(result, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ContinuityStoreError(
                "CONTINUITY_RELATION_INVALID", "关系结果不可持久化"
            ) from exc
        classification = result.get("classification")
        if not isinstance(classification, str) or not classification:
            raise ContinuityStoreError(
                "CONTINUITY_RELATION_INVALID", "关系分类不合法"
            )
        branches = result.get("branches", [])
        if not isinstance(branches, list) or any(
            not self._valid_hex(item, 32) for item in branches
        ):
            raise ContinuityStoreError(
                "CONTINUITY_RELATION_INVALID", "关系分支不合法"
            )
        seen = result.get("seen_branches", [])
        if not isinstance(seen, list) or any(
            not self._valid_hex(item, 32) for item in seen
        ):
            raise ContinuityStoreError(
                "CONTINUITY_RELATION_INVALID", "关系已见分支不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            now = self._now()
            relation = _copy(result)
            relation["recorded_at"] = now
            scope["relation"] = relation
            scope["branches"] = sorted(set(branches))
            seen_set = list(scope.get("seen_branches", []))
            for item in [*seen, *branches]:
                if item not in seen_set:
                    seen_set.append(item)
            scope["seen_branches"] = seen_set
            choice = scope.get("choice")
            if (
                isinstance(choice, dict)
                and not choice.get("invalidated")
                and set(choice.get("viewed_branches") or [])
                != set(scope["branches"])
            ):
                choice["invalidated"] = True
                choice["invalidated_at"] = now
                choice["invalidation_reason"] = "RELATION_BRANCH_CHANGED"
            scope["updated_at"] = now
            self._write_under_lock(state)
            return _copy(relation)

    def record_branch_seen(
        self,
        kind: str,
        target: str,
        config_generation: str,
        snapshot_id: str,
    ) -> list[str]:
        self._validate_remote_scope(kind, target, config_generation)
        if not self._valid_hex(snapshot_id, 32):
            raise ContinuityStoreError(
                "CONTINUITY_BRANCH_INVALID", "分支标识不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            now = self._now()
            seen = list(scope.get("seen_branches", []))
            if snapshot_id not in seen:
                seen.append(snapshot_id)
            scope["seen_branches"] = seen
            choice = scope.get("choice")
            if (
                isinstance(choice, dict)
                and not choice.get("invalidated")
                and snapshot_id not in (choice.get("viewed_branches") or [])
            ):
                choice["invalidated"] = True
                choice["invalidated_at"] = now
                choice["invalidation_reason"] = "NEW_BRANCH"
            scope["updated_at"] = now
            self._write_under_lock(state)
            return _copy(seen)

    def record_teacher_choice(
        self,
        kind: str,
        target: str,
        config_generation: str,
        *,
        choice: str,
        viewed_branches: list[str] | tuple[str, ...],
        selected_snapshot_id: str | None = None,
        retained_branches: list[str] | tuple[str, ...] | None = None,
        local_n: int | None = None,
        binding_token: str | None = None,
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        if not isinstance(choice, str) or not choice:
            raise ContinuityStoreError(
                "CONTINUITY_CHOICE_INVALID", "教师选择不合法"
            )
        if isinstance(viewed_branches, (str, bytes)) or not isinstance(
            viewed_branches, (list, tuple)
        ):
            raise ContinuityStoreError(
                "CONTINUITY_CHOICE_INVALID", "教师所见分支不合法"
            )
        viewed = list(viewed_branches)
        if any(not self._valid_hex(item, 32) for item in viewed) or len(
            set(viewed)
        ) != len(viewed):
            raise ContinuityStoreError(
                "CONTINUITY_CHOICE_INVALID", "教师所见分支不合法"
            )
        if selected_snapshot_id is not None and not self._valid_hex(
            selected_snapshot_id, 32
        ):
            raise ContinuityStoreError(
                "CONTINUITY_CHOICE_INVALID", "所选远端分支不合法"
            )
        if retained_branches is None:
            retained = []
        else:
            if isinstance(retained_branches, (str, bytes)) or not isinstance(
                retained_branches, (list, tuple)
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_CHOICE_INVALID", "保留分支列表不合法"
                )
            retained = list(retained_branches)
            if any(
                not self._valid_hex(item, 32) for item in retained
            ) or len(set(retained)) != len(retained):
                raise ContinuityStoreError(
                    "CONTINUITY_CHOICE_INVALID", "保留分支列表不合法"
                )
        if local_n is not None and (type(local_n) is not int or local_n < 0):
            raise ContinuityStoreError(
                "CONTINUITY_CHOICE_INVALID", "教师选择的变化位置不合法"
            )
        if binding_token is not None and (
            not isinstance(binding_token, str)
            or not 16 <= len(binding_token) <= 128
        ):
            raise ContinuityStoreError(
                "CONTINUITY_CHOICE_INVALID", "教师选择绑定令牌不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            visible = set(scope.get("branches") or [])
            if not visible or set(viewed) != visible:
                raise ContinuityStoreError(
                    "CONTINUITY_CHOICE_STALE",
                    "教师选择所见分支与当前可见分支集合不一致",
                )
            if (
                selected_snapshot_id is not None
                and selected_snapshot_id not in viewed
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_CHOICE_INVALID",
                    "所选远端分支不在所见集合",
                )
            now = self._now()
            fact = {
                "choice": choice,
                "viewed_branches": sorted(viewed),
                "selected_snapshot_id": selected_snapshot_id,
                "retained_branches": sorted(retained),
                "local_n": local_n,
                "binding_token": binding_token,
                "chosen_at": now,
                "invalidated": False,
            }
            scope["choice"] = fact
            scope["updated_at"] = now
            self._write_under_lock(state)
            return _copy(fact)

    def invalidate_teacher_choice(
        self,
        kind: str,
        target: str,
        config_generation: str,
        *,
        reason: str = "CHOICE_STALE",
    ) -> dict[str, Any] | None:
        self._validate_remote_scope(kind, target, config_generation)
        with self._locked():
            state = self._load_under_lock(create=False)
            key = _scope_key(
                state["device_id"],
                state["generation"],
                state.get("profile_id"),
                kind,
                target,
                config_generation,
            )
            scope = (state.get("scopes") or {}).get(key)
            if not isinstance(scope, dict):
                return None
            choice = scope.get("choice")
            if not isinstance(choice, dict):
                return None
            if not choice.get("invalidated"):
                now = self._now()
                choice["invalidated"] = True
                choice["invalidated_at"] = now
                choice["invalidation_reason"] = str(reason or "CHOICE_STALE")[:80]
                scope["updated_at"] = now
                self._write_under_lock(state)
            return _copy(choice)

    def record_operation_relation(
        self,
        operation_id: str,
        *,
        state: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        if state not in ("pending", "complete"):
            raise ContinuityStoreError(
                "CONTINUITY_OPERATION_INVALID", "关系记录状态不合法"
            )
        with self._locked():
            ledger = self._load_under_lock(create=True)
            op = (ledger.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_UNKNOWN", "接续操作不存在"
                )
            if not op.get("package_verified"):
                raise ContinuityStoreError(
                    "CONTINUITY_OPERATION_INVALID",
                    "包尚未核验，不能记录关系状态",
                )
            now = self._now()
            op["relation_state"] = state
            op["relation_checked_at"] = now
            op["relation_error"] = (
                None if reason is None else str(reason)[:80]
            )
            op["updated_at"] = now
            self._write_under_lock(ledger)
            return self._operation_detail_payload(ledger, op)

    def record_target_consent(
        self,
        kind: str,
        target: str,
        config_generation: str,
        *,
        consent_version: int = 1,
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        if type(consent_version) is not int or consent_version <= 0:
            raise ContinuityStoreError(
                "CONTINUITY_CONSENT_INVALID", "目标许可版本不合法"
            )
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            now = self._now()
            existing_alias = scope.get("device_alias")
            if isinstance(existing_alias, dict) and isinstance(
                existing_alias.get("alias"), str
            ):
                alias = existing_alias["alias"]
            else:
                alias = "dev_" + secrets.token_hex(12)
                scope["device_alias"] = {
                    "alias": alias,
                    "assigned_at": now,
                    "target_kind": kind,
                    "config_generation": config_generation,
                }
            previous_consent = scope.get("target_consent")
            consent = {
                "consented": True,
                "consent_version": consent_version,
                "consented_at": now,
                "target_kind": kind,
                "config_generation": config_generation,
            }
            if isinstance(previous_consent, dict) and previous_consent.get(
                "empty_root_confirmed"
            ) is True:
                consent["empty_root_confirmed"] = True
                consent["empty_root_confirmed_at"] = previous_consent.get(
                    "empty_root_confirmed_at"
                )
            scope["target_consent"] = consent
            scope["updated_at"] = now
            self._write_under_lock(state)
            return {
                "alias": alias,
                "target_consent": _copy(consent),
                "device_alias": _copy(scope["device_alias"]),
            }

    def confirm_empty_target_root(
        self, kind: str, target: str, config_generation: str
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        with self._locked():
            state = self._load_under_lock(create=True)
            _, scope = self._scope_for_fields(
                state, kind, target, config_generation
            )
            consent = scope.get("target_consent")
            if not isinstance(consent, dict) or consent.get("consented") is not True:
                raise ContinuityStoreError(
                    "CONTINUITY_CONSENT_REQUIRED", "目标尚未取得明确许可"
                )
            now = self._now()
            consent["empty_root_confirmed"] = True
            consent["empty_root_confirmed_at"] = now
            scope["updated_at"] = now
            self._write_under_lock(state)
            return _copy(consent)

    def confirm_manual_origin_adoption(
        self,
        kind: str,
        target: str,
        config_generation: str,
        *,
        snapshot_id: str,
        package_sha256: str,
        package_size: int,
        family_id: str,
        change_seq: int,
        source_state: str,
        parent_snapshot_id: str | None = None,
        parent_package_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly establish B/K for the actually installed manual origin.

        The candidate must match the restore-committed webdav origin for this
        exact current D/G/T/C scope and an already verified package fact; no
        other point, old generation or external descriptor can be adopted.
        """
        self._validate_remote_scope(kind, target, config_generation)
        if kind != "webdav":
            raise ContinuityStoreError(
                "CONTINUITY_ORIGIN_INVALID", "仅支持已确认的 WebDAV 手工原件"
            )
        if (
            not self._valid_hex(snapshot_id, 32)
            or not self._valid_hex(package_sha256, 64)
            or type(package_size) is not int
            or package_size <= 0
            or not isinstance(family_id, str)
            or not 16 <= len(family_id) <= 64
            or type(change_seq) is not int
            or change_seq < 0
            or source_state not in ("root", "parent")
        ):
            raise ContinuityStoreError(
                "CONTINUITY_ORIGIN_INVALID", "手工原件核对字段不合法"
            )
        if source_state == "parent":
            if (
                not self._valid_hex(parent_snapshot_id, 32)
                or not self._valid_hex(parent_package_sha256, 64)
                or parent_snapshot_id == snapshot_id
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_ORIGIN_INVALID", "手工原件父点不合法"
                )
        elif parent_snapshot_id is not None or parent_package_sha256 is not None:
            raise ContinuityStoreError(
                "CONTINUITY_ORIGIN_INVALID", "根原件不得携带父点"
            )
        with self._locked():
            state = self._load_under_lock(create=False)
            if state.get("restore") is not None:
                raise ContinuityStoreError(
                    "CONTINUITY_RESTORE_PENDING", "恢复尚未确认完成"
                )
            key = _scope_key(
                state["device_id"],
                state["generation"],
                state.get("profile_id"),
                kind,
                target,
                config_generation,
            )
            scope = (state.get("scopes") or {}).get(key)
            if not isinstance(scope, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_ORIGIN_MISSING", "当前作用域没有可确认的手工原件"
                )
            manual = scope.get("manual_origin")
            if not isinstance(manual, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_ORIGIN_MISSING", "未找到已实际安装的手工原件"
                )
            expected = {
                "kind": "webdav",
                "target": target,
                "config_generation": config_generation,
                "device_id": state["device_id"],
                "generation": state["generation"],
                "snapshot_id": snapshot_id,
                "package_sha256": package_sha256,
                "package_size": package_size,
                "family_id": family_id,
                "change_seq": change_seq,
                "installed_reopened": True,
            }
            for field, value in expected.items():
                if manual.get(field) != value:
                    raise ContinuityStoreError(
                        "CONTINUITY_ORIGIN_MISMATCH",
                        "候选点与当前代已安装手工原件不一致",
                    )
            if (
                state.get("profile_id") != family_id
                or manual.get("package_name") is None
                or state.get("observed_n") is None
            ):
                raise ContinuityStoreError(
                    "CONTINUITY_ORIGIN_MISMATCH", "当前档案作用域不一致"
                )
            packages = scope.get("verified_packages")
            fact = (
                packages.get(snapshot_id)
                if isinstance(packages, dict)
                else None
            )
            if not isinstance(fact, dict):
                raise ContinuityStoreError(
                    "CONTINUITY_ORIGIN_UNVERIFIED", "候选原件尚未完整核验"
                )
            for field in (
                "package_sha256",
                "package_size",
                "family_id",
                "change_seq",
            ):
                if fact.get(field) != expected[field]:
                    raise ContinuityStoreError(
                        "CONTINUITY_ORIGIN_MISMATCH",
                        "已核原件与手工安装点不一致",
                    )
            if fact.get("source_state") != source_state or fact.get(
                "parent_snapshot_id"
            ) != parent_snapshot_id or fact.get(
                "parent_package_sha256"
            ) != parent_package_sha256:
                raise ContinuityStoreError(
                    "CONTINUITY_ORIGIN_MISMATCH", "已核原件来源与候选不一致"
                )
            existing_base = scope.get("base")
            coverage = scope.setdefault("coverage", _empty_coverage())
            if isinstance(existing_base, dict):
                if (
                    existing_base.get("snapshot_id") == snapshot_id
                    and existing_base.get("package_sha256") == package_sha256
                ):
                    return {
                        "adopted": True,
                        "duplicate": True,
                        "coverage": _copy(coverage),
                        "base": _copy(existing_base),
                        "manual_origin": _copy(manual),
                    }
                raise ContinuityStoreError(
                    "CONTINUITY_ORIGIN_CONFLICT", "当前作用域已有不同基准点"
                )
            now = self._now()
            point = {
                "snapshot_id": snapshot_id,
                "package_sha256": package_sha256,
                "package_size": package_size,
                "change_seq": change_seq,
                "adopted_at": now,
            }
            scope["base"] = _copy(point)
            scope["inherited_point"] = _copy(point)
            coverage.update(
                {
                    "k": change_seq,
                    "snapshot_id": snapshot_id,
                    "package_sha256": package_sha256,
                    "package_size": package_size,
                    "confirmed_at": None,
                    "established_by": "adoption",
                    "adopted_at": now,
                }
            )
            scope["last_adoption"] = {
                "at": now,
                "n": change_seq,
                "snapshot_id": snapshot_id,
                "package_sha256": package_sha256,
                "package_size": package_size,
                "target_name": manual.get("package_name"),
                "confirmed_manual_origin": True,
            }
            manual["confirmed_at"] = now
            scope.pop("last_failure", None)
            scope["updated_at"] = now
            self._write_under_lock(state)
            return {
                "adopted": True,
                "duplicate": False,
                "coverage": _copy(coverage),
                "base": _copy(point),
                "manual_origin": _copy(manual),
            }

    def scope_facts(
        self, kind: str, target: str, config_generation: str
    ) -> dict[str, Any]:
        self._validate_remote_scope(kind, target, config_generation)
        with self._locked():
            state = self._load_under_lock(create=False)
            key = _scope_key(
                state["device_id"],
                state["generation"],
                state.get("profile_id"),
                kind,
                target,
                config_generation,
            )
            scope = (state.get("scopes") or {}).get(key)
            if not isinstance(scope, dict):
                scope = _empty_scope(
                    scope_key=key,
                    device_id=state["device_id"],
                    generation=state["generation"],
                    profile_id=state.get("profile_id"),
                    kind=kind,
                    target=target,
                    config_generation=config_generation,
                    now=self._now(),
                )
            else:
                _ensure_scope_v2_fields(scope)
            return _copy(scope)

    def invalidate_operation(self, operation_id: str, code: str) -> None:
        """Retire one in-flight operation so its late result cannot confirm."""
        with self._locked():
            state = self._load_under_lock(create=True)
            op = (state.get("operations") or {}).get(operation_id)
            if not isinstance(op, dict):
                return
            if op.get("stage") in ("intent", "frozen", "uploading", "pending_result"):
                if op.get("stage") in ("uploading", "pending_result"):
                    op["possibly_sent"] = True
                    op["transport_accepted"] = True
                op["stage"] = "stale"
                op["last_error"] = str(code or "CONTINUITY_RESULT_STALE")[:80]
                op["updated_at"] = self._now()
                self._write_under_lock(state)

    def retire_operations(
        self, operation_ids: list[str], *, code: str = "HOST_RETIRED"
    ) -> None:
        if not operation_ids:
            return
        with self._locked():
            state = self._load_under_lock(create=True)
            changed = False
            operations = state.get("operations") or {}
            for operation_id in operation_ids:
                op = operations.get(operation_id)
                if not isinstance(op, dict):
                    continue
                stage_before = op.get("stage")
                if stage_before in (
                    "intent",
                    "frozen",
                    "uploading",
                    "pending_result",
                ):
                    if stage_before in ("uploading", "pending_result"):
                        op["possibly_sent"] = True
                        op["transport_accepted"] = True
                    op["stage"] = "stale"
                    op["last_error"] = str(code or "HOST_RETIRED")[:80]
                    op["updated_at"] = self._now()
                    changed = True
            if changed:
                self._write_under_lock(state)

    def _record_verified_package_in_scope(
        self,
        scope: dict[str, Any],
        op: dict[str, Any],
        now: str,
    ) -> None:
        _ensure_scope_v2_fields(scope)
        snapshot_id = op.get("snapshot_id")
        package_sha = op.get("package_sha256")
        package_size = op.get("package_size")
        if (
            not isinstance(snapshot_id, str)
            or not isinstance(package_sha, str)
            or type(package_size) is not int
            or package_size <= 0
        ):
            return
        source = op.get("source") if isinstance(op.get("source"), dict) else {}
        family_id = source.get("family_id") or op.get("profile_id")
        change_seq = source.get("change_seq")
        if type(change_seq) is not int:
            change_seq = op.get("n")
        created_at = op.get("manifest_created_at")
        if not isinstance(created_at, str) or not created_at:
            created_at = now
        packages = scope.setdefault("verified_packages", {})
        packages[snapshot_id] = {
            "snapshot_id": snapshot_id,
            "package_sha256": package_sha,
            "package_size": package_size,
            "family_id": family_id,
            "change_seq": change_seq,
            "created_at": created_at,
            "source_state": source.get("state", "unknown"),
            "parent_snapshot_id": source.get("parent_snapshot_id"),
            "parent_package_sha256": source.get("parent_package_sha256"),
            "verified_at": now,
        }

    def record_upload_proof(
        self,
        operation_id: str,
        *,
        remote_name: str,
        remote_size: int,
        remote_sha256: str,
        active_operation_ids: set[str] | list[str] | None = None,
        descriptor_required: bool = False,
        reconcile: bool = False,
    ) -> dict[str, Any]:
        with self._locked():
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
                if not reconcile:
                    return {
                        "state": "stale",
                        "scope_current": False,
                        "updated_k": False,
                        "error_code": str(
                            op.get("last_error") or "CONTINUITY_RESULT_STALE"
                        ),
                    }
                if not op.get("possibly_sent") or not op.get("upload_started_at"):
                    return {
                        "state": "stale",
                        "scope_current": False,
                        "updated_k": False,
                        "error_code": "CONTINUITY_UPLOAD_NOT_SENT",
                    }
            scope_current = self._operation_in_current_scope(state, op)
            if not scope_current and reconcile:
                # An explicit cold-reopen audit may confirm the original
                # operation in its own still-existing old C scope after a
                # credential resave.  It never touches the new current scope.
                try:
                    expected_scope_key = _scope_key(
                        state["device_id"],
                        state["generation"],
                        state.get("profile_id"),
                        str(op.get("category") or ""),
                        str(op.get("target") or ""),
                        str(op.get("config_generation") or ""),
                    )
                except Exception:
                    expected_scope_key = None
                scope_current = bool(
                    state.get("restore") is None
                    and op.get("device_id") == state.get("device_id")
                    and op.get("generation") == state.get("generation")
                    and op.get("profile_id") == state.get("profile_id")
                    and op.get("scope_key") == expected_scope_key
                    and expected_scope_key is not None
                )
            if not scope_current:
                if stage != "confirmed" and not reconcile:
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
                own = scope.setdefault("own_published", [])
                if isinstance(own, list) and op.get("snapshot_id") not in own:
                    own.append(op.get("snapshot_id"))
                    scope["updated_at"] = self._now()
                    self._write_under_lock(state)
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
            if stage not in ("uploading", "pending_result") and not (
                reconcile and stage in ("stale", "failed", "canceled", "superseded")
            ):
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
            op["possibly_sent"] = True
            op["transport_accepted"] = True
            op["package_verified"] = True
            op["verified_at"] = now
            op["settled_at"] = now
            if op.get("accepted_at") is None:
                op["accepted_at"] = now
            if descriptor_required or op.get("descriptor_required"):
                op["descriptor_required"] = True
                if op.get("descriptor_state") not in ("complete",):
                    op["descriptor_state"] = "pending"
                op["relation_state"] = "pending"
            else:
                op["descriptor_required"] = False
                if op.get("descriptor_state") in (None, "legacy"):
                    op["descriptor_state"] = "legacy"
                if not op.get("relation_state"):
                    op["relation_state"] = "legacy"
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
            # WD4's latest confirmed upload is ordered by operation/confirmation
            # order, not by K advancement, duplicate callbacks, late older
            # answers or max wall-clock time.  The legacy K-coupled record
            # above stays unchanged for WD1 compatibility.
            latest_upload = scope.get("latest_confirmed_upload")
            replace_latest = True
            op_seq = op.get("start_seq")
            if isinstance(latest_upload, dict):
                prev_seq = latest_upload.get("start_seq")
                if type(prev_seq) is int:
                    replace_latest = (
                        type(op_seq) is int and op_seq > prev_seq
                    )
                elif type(op_seq) is not int:
                    replace_latest = True
            if replace_latest:
                trigger = op.get("trigger")
                scope["latest_confirmed_upload"] = {
                    "at": now,
                    "n": n,
                    "trigger": trigger
                    if trigger in ("manual", "scheduled")
                    else None,
                    "start_seq": op_seq if type(op_seq) is int else None,
                    "snapshot_id": op["snapshot_id"],
                    "package_sha256": op["package_sha256"],
                    "package_size": op["package_size"],
                    "target_name": op["target_name"],
                }
            self._record_verified_package_in_scope(scope, op, now)
            own = scope.setdefault("own_published", [])
            if isinstance(own, list) and op.get("snapshot_id") not in own:
                own.append(op.get("snapshot_id"))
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
                if other.get("descriptor_required") and other.get(
                    "descriptor_state"
                ) in ("pending", "failed"):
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
        with self._locked():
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
            op["possibly_sent"] = True
            op["transport_accepted"] = True
            op["package_verified"] = False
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
        with self._locked():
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
                op["possibly_sent"] = True
                op["transport_accepted"] = True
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
                    op["possibly_sent"] = True
                    op["transport_accepted"] = True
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
        with self._locked():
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
                    "device_id": state.get("device_id"),
                    "generation": state.get("generation"),
                    "profile_id": state.get("profile_id"),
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
        target: str | None = None,
        config_generation: str | None = None,
    ) -> None:
        if destination not in ("local", "webdav", "nextcloud"):
            raise ContinuityStoreError("CONTINUITY_TARGET_INVALID", "计划目标不合法")
        with self._locked():
            state = self._load_under_lock(create=True)
            state["plan_success"] = {
                "at": self._now(),
                "destination": destination,
                "full": bool(full),
                "name": str(name),
                "target": target if isinstance(target, str) else None,
                "config_generation": (
                    config_generation
                    if isinstance(config_generation, str)
                    else None
                ),
                "device_id": state.get("device_id"),
                "generation": state.get("generation"),
                "profile_id": state.get("profile_id"),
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
        with self._locked():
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
        with self._locked():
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
        with self._locked():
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
        with self._locked():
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
        with self._locked():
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
                    scope = _empty_scope(
                        scope_key=scope_key,
                        device_id=state["device_id"],
                        generation=new_generation,
                        profile_id=state.get("profile_id"),
                        kind=kind,
                        target=target,
                        config_generation=config_generation,
                        now=now,
                    )
                    scope["last_confirmed_upload"] = (
                        previous_upload
                        if isinstance(previous_upload, dict)
                        else None
                    )
                    scopes[scope_key] = scope
                else:
                    _ensure_scope_v2_fields(scope)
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
                        point = {
                            "snapshot_id": transition_dict["snapshot_id"],
                            "package_sha256": transition_dict["package_sha256"],
                            "package_size": transition_dict.get("package_bytes"),
                            "change_seq": target_n,
                            "adopted_at": now,
                        }
                        scope["base"] = _copy(point)
                        scope["inherited_point"] = _copy(point)
                        scope.get("verified_packages", {})[
                            transition_dict["snapshot_id"]
                        ] = {
                            **point,
                            "family_id": target_profile,
                            "created_at": transition_dict.get(
                                "source_identity", {}
                            ).get("created_at")
                            if isinstance(transition_dict.get("source_identity"), dict)
                            else now,
                            "source_state": "unknown",
                            "parent_snapshot_id": None,
                            "parent_package_sha256": None,
                            "verified_at": now,
                        }
                    scope.pop("last_failure", None)
                else:
                    # Untrusted adoption is not a coverage proof; isolate any
                    # previous K for this generation.
                    scope["last_failure"] = {
                        "at": now,
                        "code": "CONTINUITY_ADOPTION_UNVERIFIED",
                        "stage": "restore",
                    }
                    manual = context.get("manual_origin")
                    if kind == "webdav" and manual is True:
                        package_name = context.get("target_name")
                        snapshot_id = transition_dict.get("snapshot_id")
                        package_sha = transition_dict.get("package_sha256")
                        package_bytes = transition_dict.get("package_bytes")
                        match = (
                            re.fullmatch(
                                r"kgm-backup-\d{8}T\d{6}Z-([0-9a-f]{32})\.kgmbackup",
                                package_name,
                            )
                            if isinstance(package_name, str)
                            else None
                        )
                        if (
                            match is not None
                            and match.group(1) == snapshot_id
                            and isinstance(snapshot_id, str)
                            and len(snapshot_id) == 32
                            and all(c in "0123456789abcdef" for c in snapshot_id)
                            and isinstance(package_sha, str)
                            and len(package_sha) == 64
                            and all(c in "0123456789abcdef" for c in package_sha)
                            and type(package_bytes) is int
                            and package_bytes > 0
                            and type(target_n) is int
                            and target_n >= 0
                            and isinstance(target_profile, str)
                            and target_profile
                        ):
                            scope["manual_origin"] = {
                                "kind": "webdav",
                                "target": target,
                                "config_generation": config_generation,
                                "device_id": state["device_id"],
                                "generation": new_generation,
                                "package_name": package_name,
                                "snapshot_id": snapshot_id,
                                "package_sha256": package_sha,
                                "package_size": package_bytes,
                                "family_id": target_profile,
                                "change_seq": target_n,
                                "restore_operation_id": operation_id,
                                "installed_reopened": True,
                                "recorded_at": now,
                                "confirmed_at": None,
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
    def workbench_probe(self) -> dict[str, Any]:
        """Read-only ledger revision probe; never creates or migrates files."""
        if getattr(self, "unavailable", False):
            return {
                "object_id": id(self),
                "unavailable": True,
                "present": False,
                "sha256": None,
                "version": None,
            }
        with self._locked():
            try:
                raw = self._read_file()
            except ContinuityStoreError as exc:
                return {
                    "object_id": id(self),
                    "read_error": str(exc.code),
                    "present": None,
                    "sha256": None,
                    "version": None,
                }
            if raw is None:
                return {
                    "object_id": id(self),
                    "present": False,
                    "sha256": None,
                    "size": 0,
                    "version": None,
                }
            digest = hashlib.sha256(raw).hexdigest()
            try:
                header = self._parse_ledger_json(raw)
                version = (
                    header.get("version")
                    if type(header.get("version")) is int
                    else None
                )
                result = {
                    "object_id": id(self),
                    "present": True,
                    "sha256": digest,
                    "size": len(raw),
                    "version": version,
                }
                if version is None:
                    result["read_error"] = (
                        "CONTINUITY_LEDGER_VERSION_INVALID"
                    )
                return result
            except ContinuityStoreError as exc:
                return {
                    "object_id": id(self),
                    "present": True,
                    "read_error": str(exc.code),
                    "sha256": digest,
                    "size": len(raw),
                    "version": None,
                }

    def workbench_snapshot(
        self,
        kind: str = "webdav",
        target: str | None = None,
        config_generation: str | None = None,
    ) -> dict[str, Any]:
        """Return one read-only, coherent ledger snapshot for WD4 projection.

        No network, no writes and no creation of a missing ledger; callers
        must sanitize/project it before it crosses the bridge.  ``target`` and
        ``config_generation`` may be omitted for an unconfigured WebDAV target
        so local backup success still has a current-archive snapshot.
        """
        has_scope = target is not None or config_generation is not None
        if has_scope:
            self._validate_remote_scope(
                kind,
                target if isinstance(target, str) else "",
                config_generation
                if isinstance(config_generation, str)
                else "",
            )
        with self._locked():
            raw = self._read_file()
            state = self._load_under_lock(
                create=False, read_only=True
            )
            ledger_present = raw is not None
            scope_key = None
            scope = None
            operations: list[dict[str, Any]] = []
            if has_scope and target and config_generation:
                scope_key = _scope_key(
                    state["device_id"],
                    state["generation"],
                    state.get("profile_id"),
                    kind,
                    target,
                    config_generation,
                )
                candidate = (state.get("scopes") or {}).get(scope_key)
                if isinstance(candidate, dict):
                    scope = candidate
                    operations = [
                        _copy(op)
                        for op in (state.get("operations") or {}).values()
                        if isinstance(op, dict)
                        and op.get("scope_key") == scope_key
                    ]
            return {
                "ledger_present": ledger_present,
                "device_id": state.get("device_id"),
                "generation": state.get("generation"),
                "profile_id": state.get("profile_id"),
                "restore_pending": state.get("restore") is not None,
                "config_pending": bool(state.get("config_transitions")),
                "scope": _copy(scope) if isinstance(scope, dict) else None,
                "operations": operations,
                "last_local_success": _copy(
                    state.get("last_local_success")
                ),
                "plan_success": _copy(state.get("plan_success")),
            }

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
            with self._locked():
                state = self._load_under_lock(
                    create=False, read_only=True
                )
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
    "LEGACY_LEDGER_VERSION",
    "MAX_LEDGER_BYTES",
    "MAX_OPERATIONS",
    "MAX_SCOPES",
    "REMOTE_KINDS",
    "STORE_DIR_NAME",
    "UnavailableContinuityStore",
    "V1_BACKUP_FILE_NAME",
    "is_operation_unresolved",
    "target_key",
]
