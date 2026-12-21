"""Bounded local diagnostic events for the in-app feedback entry.

The store records small, fixed-shape events *at the time the original
operation happens*.  The fixed vocabulary — event types, results and the
finite error-code set — is owned by :mod:`app.diagnostics_contract` and
shared with the transport model and the collaboration receiver, so every
recorded (and forwarded) code is a real fixed code or a fixed family
classification; anything unclassified is merged to ``UNKNOWN_ERROR``.

Recorded sources:

- the desktop host Word save channels (``export_word``),
- the desktop backup engines (``local_backup`` / ``webdav_backup``),
- the update discovery/download state machine (``update_check`` /
  ``update_download``),
- the real local API record-save routes (``save_daily_plan`` …), wrapped by
  :func:`records_save_event`, which records every success and every
  validation/conflict/storage failure with a fixed classification and never
  the route's own raw identifiers or exception text.

An eligible complete-backup weekly-plan validation failure may also carry one
strictly whitelisted detail row in the same JSON container's local-only
``weekly_backup_details`` list.  That list is bound to the event list by
index, is never returned by :func:`recent_events` and is never attached to
feedback.

Never recorded: input content, raw logs, exception text, paths, URLs,
originals, business ids or credentials.  A failure of this module
(recording, persisting or reading) must never hinder the business
operation: every public entry swallows its own errors and stays
best-effort.

Bounded by design:

- the process keeps at most ``MAX_STORED_EVENTS`` events and drops events
  older than ``MAX_AGE_DAYS`` (the retention also applies when a restarted
  application reloads the file);
- the feedback attachment reads only the newest events inside a
  ``FEEDBACK_WINDOW_DAYS`` window, capped at ``FEEDBACK_MAX_EVENTS`` items;
- persistence is one small JSON file under the configured data directory
  (never anywhere else; an unconfigured store is memory-only), written
  atomically.  The memory update, the pruning and the file write happen
  under one lock hold, so concurrent recorders cannot interleave partial
  snapshots and an older snapshot can never overwrite a newer one.  The
  directory swap, the bounded recovery read and the snapshot replacement
  of a rebind run under the same lock, so a slow read for one directory
  can never leak into another directory's snapshot;
- the file read is bounded (at most ``MAX_STORE_FILE_BYTES`` plus one byte)
  and a corrupt or oversized file is ignored, never repaired in place.

The store is process-memory shared between the desktop host threads and the
local API server thread; the feedback form reads it through the local API only.
"""

from __future__ import annotations

import functools
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.diagnostics_contract import (
    ERROR_CODES,
    EVENT_TYPES,
    RESULTS,
    TIME_PATTERN,
    UNKNOWN_ERROR,
    normalize_error_code,
)

__all__ = [
    "EVENT_TYPES",
    "RESULTS",
    "ERROR_CODES",
    "FEEDBACK_WINDOW_DAYS",
    "FEEDBACK_MAX_EVENTS",
    "MAX_STORED_EVENTS",
    "MAX_AGE_DAYS",
    "configure",
    "record",
    "recent_events",
    "normalize_weekly_diagnostic",
    "records_save_event",
    "save_error_code",
    "DiagnosticsStore",
]

# Store bounds.
MAX_STORED_EVENTS = 200
MAX_AGE_DAYS = 30
# Feedback attachment bounds (the bounded window handed to the form).
FEEDBACK_WINDOW_DAYS = 7
FEEDBACK_MAX_EVENTS = 50
# One store file is at most this big; the valid event list stays far below.
MAX_STORE_FILE_BYTES = 512 * 1024

_STORE_FILENAME = "diagnostics-events.json"
_STORE_VERSION = 1

# Windows transient os.replace failures: access, sharing and lock violations.
_REPLACE_RETRY_WINERRORS = frozenset({5, 32, 33})
_REPLACE_RETRY_DELAYS = (0.005, 0.01, 0.02, 0.04)

_WEEKLY_BACKUP_SUBCODE = "BACKUP_WEEKLY_INPUT_INVALID"
_WEEKLY_DIAGNOSTIC_KEYS = frozenset(
    ("task_type", "draft_version", "field_path")
)
_WEEKLY_DIAGNOSTIC_TASK_TYPES = (
    "weekly_environment_setup",
    "weekly_materials_generate",
)
_WEEKLY_DIAGNOSTIC_FIELD_PATH = "dependencies.selected"
_WEEKLY_DIAGNOSTIC_MAX_DRAFT_VERSION = 2_147_483_647
_WEEKLY_DETAIL_EVENT_CODES = {
    "local_backup": "BACKUP_FAILED",
    "webdav_backup": "WEBDAV_BACKUP_FAILED",
}
_WEEKLY_DETAIL_ROW_KEYS = _WEEKLY_DIAGNOSTIC_KEYS | {
    "event_index",
    "event_type",
    "time",
    "subcode",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _format_time(value: datetime) -> str:
    """UTC second-resolution stamp: ``YYYY-MM-DDTHH:MM:SSZ``."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )


def normalize_weekly_diagnostic(value: object) -> dict | None:
    """Return one strict whitelisted weekly detail copy, or None.

    Only a native ``dict`` with exactly three native values survives;
    extra keys, non-native types, booleans as integers and any value
    outside the whitelist are dropped.  This function is pure.
    """
    if type(value) is not dict or len(value) != 3:
        return None
    keys = list(value)
    if any(type(key) is not str for key in keys):
        return None
    if set(keys) != _WEEKLY_DIAGNOSTIC_KEYS:
        return None
    task_type = value["task_type"]
    draft_version = value["draft_version"]
    field_path = value["field_path"]
    if (
        type(task_type) is not str
        or task_type not in _WEEKLY_DIAGNOSTIC_TASK_TYPES
    ):
        return None
    if (
        type(field_path) is not str
        or field_path != _WEEKLY_DIAGNOSTIC_FIELD_PATH
    ):
        return None
    if type(draft_version) is not int:
        return None
    if not 1 <= draft_version <= _WEEKLY_DIAGNOSTIC_MAX_DRAFT_VERSION:
        return None
    return {
        "task_type": task_type,
        "draft_version": draft_version,
        "field_path": field_path,
    }


def _build_weekly_detail(event: dict, normalized: dict | None) -> dict | None:
    """Build a filtered local detail copy for one eligible event, if any."""
    if normalized is None:
        return None
    if event.get("result") != "failed":
        return None
    if (
        _WEEKLY_DETAIL_EVENT_CODES.get(event.get("event_type"))
        != event.get("error_code")
    ):
        return None
    return {
        "event_type": event["event_type"],
        "time": event["time"],
        "subcode": _WEEKLY_BACKUP_SUBCODE,
        "task_type": normalized["task_type"],
        "draft_version": normalized["draft_version"],
        "field_path": normalized["field_path"],
    }


def _restore_weekly_detail(
    row: object,
    events_by_index: dict[int, dict],
) -> tuple[int, dict] | None:
    """Validate one persisted detail row against the valid event it binds."""
    if type(row) is not dict:
        return None
    keys = list(row)
    if (
        len(keys) != len(_WEEKLY_DETAIL_ROW_KEYS)
        or any(type(key) is not str for key in keys)
        or set(keys) != _WEEKLY_DETAIL_ROW_KEYS
    ):
        return None
    event_index = row["event_index"]
    if type(event_index) is not int:
        return None
    event = events_by_index.get(event_index)
    if event is None:
        return None
    normalized = normalize_weekly_diagnostic(
        {key: row[key] for key in _WEEKLY_DIAGNOSTIC_KEYS}
    )
    expected = _build_weekly_detail(event, normalized)
    if expected is None:
        return None
    if {key: row[key] for key in expected} != expected:
        return None
    return event_index, expected


def _valid_event_dict(value: object) -> bool:
    """Strict shape check for one event (no extra keys, fixed enums)."""
    if not isinstance(value, dict):
        return False
    if set(value) != {"event_type", "time", "result", "error_code"}:
        return False
    if value.get("event_type") not in EVENT_TYPES:
        return False
    if value.get("result") not in RESULTS:
        return False
    time_value = value.get("time")
    if not isinstance(time_value, str) or TIME_PATTERN.match(time_value) is None:
        return False
    try:
        _parse_time(time_value)
    except ValueError:
        return False
    code = value.get("error_code")
    if value.get("result") in ("failed", "unknown"):
        if not isinstance(code, str) or code not in ERROR_CODES:
            return False
    else:
        if code is not None:
            return False
    return True


class DiagnosticsStore:
    """Thread-safe bounded event ring with best-effort file persistence."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        self._events: list[dict] = []
        self._weekly_details: dict[int, dict] = {}
        self._data_dir: Path | None = (
            Path(data_dir) if data_dir is not None else None
        )
        if self._data_dir is not None:
            self._load()

    # -- configuration ----------------------------------------------------
    def bind(self, data_dir: str | Path | None) -> None:
        """(Re)bind the persistence directory; reload from it.

        Rebinding to a *different* directory resets the in-memory events to
        that directory's file (tests rely on this for isolation); rebinding
        to the same directory keeps the in-memory state.  The directory
        swap, the bounded recovery read and the snapshot replacement run
        under the same lock as ``record``/``recent_events``: a slow (or
        blocked) read for one directory can never interleave with a rebind
        and leak that directory's events into another root's snapshot.
        """
        new_dir = Path(data_dir) if data_dir is not None else None
        with self._lock:
            if new_dir == self._data_dir:
                return
            self._data_dir = new_dir
            self._events = []
            self._weekly_details = {}
            if new_dir is not None:
                self._load_locked()

    # -- persistence -------------------------------------------------------
    def _store_path(self) -> Path | None:
        data_dir = self._data_dir
        if data_dir is None:
            return None
        return data_dir / _STORE_FILENAME

    def _load(self) -> None:
        """Reload the bounded snapshot; never raises (lock-taking entry)."""
        with self._lock:
            self._load_locked()

    def _load_locked(self) -> None:
        """Bounded recovery read; the caller must already hold ``self._lock``.

        The read is bounded (at most one byte past the cap), and the
        historical retention (count and age) applies to the recovered
        events exactly as it does to new ones.  Split from ``_load`` so
        ``bind`` can order the swap, the read and the snapshot replacement
        atomically without recursively acquiring a plain ``Lock``.
        """
        path = self._store_path()
        if path is None:
            return
        try:
            with open(path, "rb") as handle:
                raw = handle.read(MAX_STORE_FILE_BYTES + 1)
        except OSError:
            return
        if len(raw) > MAX_STORE_FILE_BYTES:
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return
        if not isinstance(payload, dict):
            return
        if payload.get("version") != _STORE_VERSION:
            return
        raw_events = payload.get("events")
        if not isinstance(raw_events, list):
            return
        indexed_clean = [
            (index, event)
            for index, event in enumerate(raw_events)
            if _valid_event_dict(event)
        ]
        events_by_index = dict(indexed_clean)
        restored_details: dict[int, dict] = {}
        raw_details = payload.get("weekly_backup_details")
        if isinstance(raw_details, list):
            for row in raw_details:
                parsed = _restore_weekly_detail(row, events_by_index)
                if parsed is None:
                    continue
                event_index, detail = parsed
                if event_index not in restored_details:
                    restored_details[event_index] = detail
        clean = [event for _, event in indexed_clean]
        kept = self._retention_indices(clean)
        self._events = [clean[index] for index in kept]
        self._weekly_details = {}
        for new_index, old_clean_index in enumerate(kept):
            raw_index = indexed_clean[old_clean_index][0]
            detail = restored_details.get(raw_index)
            if detail is not None:
                self._weekly_details[new_index] = detail

    def _persist(self, events: list[dict]) -> None:
        """Write the bounded snapshot atomically; never raises.

        The caller must hold ``self._lock``: the memory update, the pruning
        and the file write stay totally ordered, so two concurrent
        recorders can never interleave partial snapshots or let an older
        snapshot overwrite a newer one.
        """
        path = self._store_path()
        data_dir = self._data_dir
        if path is None or data_dir is None:
            return
        tmp_path: Path | None = None
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            payload: dict[str, Any] = {
                "version": _STORE_VERSION,
                "events": events,
            }
            detail_rows = [
                {"event_index": index, **self._weekly_details[index]}
                for index in sorted(self._weekly_details)
                if 0 <= index < len(events)
            ]
            if detail_rows:
                payload["weekly_backup_details"] = detail_rows
            body = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            with tempfile.NamedTemporaryFile(
                mode="wb",
                delete=False,
                dir=data_dir,
                prefix=f".{_STORE_FILENAME}.",
                suffix=".tmp",
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(len(_REPLACE_RETRY_DELAYS) + 1):
                try:
                    os.replace(tmp_path, path)
                    break
                except OSError as exc:
                    if (
                        getattr(exc, "winerror", None)
                        not in _REPLACE_RETRY_WINERRORS
                        or attempt == len(_REPLACE_RETRY_DELAYS)
                    ):
                        raise
                    time.sleep(_REPLACE_RETRY_DELAYS[attempt])
            tmp_path = None
        except Exception:  # noqa: BLE001 - persistence is best effort
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    # -- reset -------------------------------------------------------------
    def clear(self) -> None:
        """Drop every stored event, in memory and on disk.

        The teacher's own reset removes these diagnostics: they contain the old
        archive's operation times and types.  Emptying the in-memory ring under
        the same lock that ``record``/``_persist`` use stops a stale queue from
        being rewritten, and the store file is truncated to an empty snapshot (a
        missing file would be recreated on the next record anyway).  Never raises.
        """
        with self._lock:
            self._events = []
            self._weekly_details = {}
            self._persist([])

    # -- retention ---------------------------------------------------------
    def _retention_indices(self, events: list[dict]) -> list[int]:
        """Indices of the events that survive age and count retention."""
        cutoff = _utcnow() - timedelta(days=MAX_AGE_DAYS)
        kept = [
            index
            for index, event in enumerate(events)
            if _parse_time(event["time"]) >= cutoff
        ]
        if len(kept) > MAX_STORED_EVENTS:
            kept = kept[-MAX_STORED_EVENTS:]
        return kept

    # -- recording ---------------------------------------------------------
    def record(
        self,
        event_type: str,
        result: str,
        error_code: str | None = None,
        *,
        weekly_diagnostic: object = None,
    ) -> bool:
        """Append one fixed-shape event; bounded and never raises.

        Returns True when the event was accepted.  Invalid combinations
        are dropped, not guessed; an out-of-vocabulary failure code merges
        to ``UNKNOWN_ERROR``.  Eligible backup failures also keep one
        filtered local-only detail row in the same container.
        """
        if result in ("failed", "unknown") and error_code is not None:
            error_code = normalize_error_code(error_code, UNKNOWN_ERROR)
        event_time = _format_time(_utcnow())
        event = {
            "event_type": event_type,
            "time": event_time,
            "result": result,
            "error_code": error_code,
        }
        if not _valid_event_dict(event):
            return False
        detail: dict | None = None
        if weekly_diagnostic is not None:
            try:
                detail = _build_weekly_detail(
                    event, normalize_weekly_diagnostic(weekly_diagnostic)
                )
            except Exception:  # noqa: BLE001 - detail never blocks the event
                detail = None
        with self._lock:
            self._events.append(event)
            if detail is not None:
                self._weekly_details[len(self._events) - 1] = detail
            kept = self._retention_indices(self._events)
            old_events = self._events
            old_details = self._weekly_details
            self._events = [old_events[index] for index in kept]
            self._weekly_details = {
                new_index: old_details[old_index]
                for new_index, old_index in enumerate(kept)
                if old_index in old_details
            }
            snapshot = list(self._events)
            self._persist(snapshot)
        return True

    # -- reading -----------------------------------------------------------
    def recent_events(
        self,
        *,
        window_days: int = FEEDBACK_WINDOW_DAYS,
        limit: int = FEEDBACK_MAX_EVENTS,
    ) -> list[dict]:
        """The bounded recent window, newest first (deep-copied dicts)."""
        window_days = max(0, int(window_days))
        limit = max(0, min(int(limit), MAX_STORED_EVENTS))
        cutoff = _utcnow() - timedelta(days=window_days)
        with self._lock:
            selected = [
                dict(event)
                for event in self._events
                if _parse_time(event["time"]) >= cutoff
            ]
        selected.reverse()
        return selected[:limit] if limit else []


# Module-level store: one per process (the desktop host threads and the
# local API server thread share it). Never written anywhere except the
# directory explicitly bound via configure().
_store = DiagnosticsStore()


def configure(data_dir: str | Path | None) -> None:
    """Bind the process store to one data directory (idempotent, no raise)."""
    try:
        _store.bind(data_dir)
    except Exception:  # noqa: BLE001 - configuration never blocks launch
        pass


def record(
    event_type: str,
    result: str,
    error_code: str | None = None,
    *,
    weekly_diagnostic: object = None,
) -> bool:
    """Record one event in the process store; never raises."""
    try:
        return _store.record(
            event_type,
            result,
            error_code,
            weekly_diagnostic=weekly_diagnostic,
        )
    except Exception:  # noqa: BLE001 - recording never hinders business
        return False


def recent_events(
    *,
    window_days: int = FEEDBACK_WINDOW_DAYS,
    limit: int = FEEDBACK_MAX_EVENTS,
) -> list[dict]:
    """Read the bounded recent window; never raises."""
    try:
        return _store.recent_events(window_days=window_days, limit=limit)
    except Exception:  # noqa: BLE001 - reading never hinders feedback
        return []


# ---------------------------------------------------------------------------
# Business record-save events (real local API write routes)
# ---------------------------------------------------------------------------


def save_error_code(exc: BaseException) -> str:
    """Classify one local save failure into the fixed diagnostics classes.

    The route's own fixed error code (which may carry structured ids) never
    travels: only the finite classification does.
    """
    from app.local.errors import LocalValidationError

    status_code = int(getattr(exc, "status_code", 0) or 0)
    if isinstance(exc, LocalValidationError) or status_code == 422:
        return "VALIDATION_FAILED"
    if status_code >= 500:
        return "STORAGE_FAILED"
    if status_code == 409:
        return "VERSION_CONFLICT"
    code = str(getattr(exc, "code", "") or "")
    if "CONFLICT" in code:
        return "VERSION_CONFLICT"
    return UNKNOWN_ERROR


def records_save_event(event_type: str) -> Callable:
    """Decorate one real record-save route with fixed diagnostics events.

    Exactly one event is recorded per route outcome: ``ok`` on success and a
    classified failure (validation / version conflict / storage) when the
    route raises — the original error still propagates unchanged, so the
    teacher-visible behaviour is untouched.  Recording itself never raises.
    """
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown diagnostics save event type: {event_type}")

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - re-raised below
                record(event_type, "failed", save_error_code(exc))
                raise
            record(event_type, "ok")
            return result

        return wrapper

    return decorator
