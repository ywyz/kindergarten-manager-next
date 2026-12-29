"""Local backup version chain and the teacher-facing schedule record.

Two responsibilities live here, both host-side and both independent of SQL,
the maintenance barrier and the restore core:

* **Version chain** — one backup series is the set of package files in one
  directory (local folder) or one WebDAV collection that follow the standard
  naming contract ``<prefix>-<utc>-<32hex>.kgmbackup``.  Only files that a
  *successful* operation produced may ever become the series head, so a
  partial upload, another series' file, or a hand-copied name can never
  advance it.  An incremental package names its direct parent; the chain is
  resolved strictly by that parent link and by the internal snapshot identity
  recorded inside the container, never by the file name alone.
* **Schedule** — the persistent teacher choice (enabled, destination, local
  time, intervals, encryption choice and the last successful point).  The
  record is a small JSON file in the application's credential root, written
  atomically with the same restricted directory primitives the WebDAV store
  uses.  It never contains a password: the encrypted-schedule password is
  kept in the Windows per-user protected store (see
  :mod:`backup_schedule_secret`).

Everything here is pure filesystem/JSON logic so it can be exercised with a
synthetic directory without any real teacher data.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import stat as stat_m
import threading
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

NAME_PREFIX = "kgm-backup-"
FINAL_PATTERN = re.compile(
    r"^kgm-backup-(\d{8}T\d{6}Z)-([0-9a-f]{32})\.kgmbackup$"
)
# A scheduled/incremental series keeps its own prefix so a manual full backup
# in the same folder is never mistaken for the head of the automatic series.
SCHEDULE_PREFIX = "kgm-auto-"
SCHEDULE_PATTERN = re.compile(
    r"^kgm-auto-(\d{8}T\d{6}Z)-([0-9a-f]{32})\.kgmbackup$"
)
_DEVICE_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

SCHEDULE_VERSION = 1
SCHEDULE_FILE_NAME = "backup-schedule.json"
STORE_DIR_NAME = "backup-schedule-store"
MAX_SCHEDULE_BYTES = 64 * 1024

DEFAULT_INTERVAL_HOURS = 24
DEFAULT_INTERVAL_DAYS = 1
DEFAULT_FULL_INTERVAL_DAYS = 7
MAX_INTERVAL_HOURS = 8760
MAX_INTERVAL_DAYS = 90
MAX_FULL_INTERVAL_DAYS = 365


class BackupChainError(RuntimeError):
    """Controlled chain/schedule refusal with a stable public code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def safe_package_name(name: object) -> str:
    """Accept one flat, legal backup *file* name for either destination.

    Local folders hold any teacher-chosen name (the native save dialog offers
    ``kindergarten-backup.kgmbackup``, and teachers rename points to things
    like ``手动完整快照.kgmbackup``), so a local name only needs to be a legal
    single ``.kgmbackup`` file name.  The stricter remote publication pattern
    is enforced separately by :func:`safe_remote_name`; a caller working with
    one WebDAV collection must use that instead.
    """
    if not isinstance(name, str) or not name:
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份文件名不合法")
    if "/" in name or "\\" in name or ":" in name:
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份文件名不合法")
    if "\x00" in name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份文件名不合法")
    if name in (".", "..") or name.endswith((".", " ")):
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份文件名不合法")
    if len(name) > 200:
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份文件名过长")
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if stem.lower() in _DEVICE_NAMES:
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份文件名不合法")
    if not name.lower().endswith(".kgmbackup"):
        raise BackupChainError(
            "BACKUP_CHAIN_NAME_INVALID", "备份文件名必须以 .kgmbackup 结尾"
        )
    return name


def safe_remote_name(name: object) -> str:
    """Accept only a name this client itself publishes to WebDAV.

    Remote names are immutable series names; a locally renamed file is never
    a valid remote version, so the strict publication pattern still applies
    where the destination is one WebDAV collection.
    """
    value = safe_package_name(name)
    if not (FINAL_PATTERN.fullmatch(value) or SCHEDULE_PATTERN.fullmatch(value)):
        raise BackupChainError(
            "BACKUP_CHAIN_NAME_INVALID", "远端备份文件名不符合版本命名规则"
        )
    return value


def stamp_name(
    prefix: str, snapshot_id: str, *, now: datetime | None = None
) -> str:
    """One deterministic series name from a snapshot id and a UTC stamp."""
    if not re.fullmatch(r"[0-9a-f]{32}", snapshot_id or ""):
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份标识不合法")
    if prefix not in (NAME_PREFIX, SCHEDULE_PREFIX):
        raise BackupChainError("BACKUP_CHAIN_NAME_INVALID", "备份名前缀不合法")
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return f"{prefix}{moment.strftime('%Y%m%dT%H%M%SZ')}-{snapshot_id}.kgmbackup"


def is_series_member(name: str, prefix: str) -> bool:
    """True for a name this client itself generated for ``prefix``."""
    pattern = SCHEDULE_PATTERN if prefix == SCHEDULE_PREFIX else FINAL_PATTERN
    return isinstance(name, str) and pattern.fullmatch(name) is not None


def is_local_package_name(name: str) -> bool:
    """True for any legal local ``.kgmbackup`` file name (teacher-renamed too)."""
    try:
        safe_package_name(name)
    except BackupChainError:
        return False
    return True


def local_series_names(folder: Path, *, prefix: str | None = None) -> list[str]:
    """Every local backup name in one folder, newest first (names only).

    ``prefix`` narrows the listing to one generated series (``kgm-backup-`` or
    ``kgm-auto-``).  Without it, every legal ``.kgmbackup`` file is listed —
    including a teacher-renamed full point such as ``手动完整快照.kgmbackup`` —
    because that file can legitimately be a series head.
    """
    root = Path(folder)
    try:
        entries = list(root.iterdir())
    except OSError as exc:
        raise BackupChainError(
            "BACKUP_CHAIN_FOLDER_UNREADABLE", "无法读取备份目录"
        ) from exc
    names = [
        item.name
        for item in entries
        if item.is_file()
        and (
            is_series_member(item.name, prefix)
            if prefix is not None
            else is_local_package_name(item.name)
        )
    ]
    names.sort(reverse=True)
    return names


@dataclass(frozen=True)
class ChainPoint:
    """One resolvable version: its safe name and its parent link."""

    name: str
    parent_name: str | None
    incremental: bool
    depth: int = 0


def resolve_chain(
    head_name: str,
    *,
    read_parent: Any,
    max_depth: int = 366,
) -> list[ChainPoint]:
    """Walk one version back to its full baseline.

    ``read_parent(name)`` must return the direct parent name recorded inside
    that container (or raise for an unknown/missing file).  A chain that ends
    without a full package, repeats a name, exceeds the depth bound, or hits a
    missing file is a controlled refusal: the caller never guesses a baseline
    by file name or ordering.
    """
    chain: list[ChainPoint] = []
    seen: set[str] = set()
    current = safe_package_name(head_name)
    while True:
        if current in seen:
            raise BackupChainError("BACKUP_CHAIN_CYCLE", "备份版本链出现循环")
        # The complete baseline consumes one slot, just as in the host.
        if len(chain) >= max_depth:
            raise BackupChainError("BACKUP_CHAIN_TOO_LONG", "备份版本链超过上限")
        seen.add(current)
        detail = read_parent(current)
        if detail is None:
            chain.append(
                ChainPoint(
                    name=current,
                    parent_name=None,
                    incremental=False,
                    depth=len(chain),
                )
            )
            break
        parent = detail.get("parent_name")
        if not isinstance(parent, str) or not parent:
            raise BackupChainError(
                "BACKUP_CHAIN_BROKEN", "增量备份缺少前序版本"
            )
        chain.append(
            ChainPoint(
                name=current,
                parent_name=safe_package_name(parent),
                incremental=True,
                depth=len(chain),
            )
        )
        current = chain[-1].parent_name or ""
    chain.reverse()
    return chain


# ---------------------------------------------------------------------------
# Schedule record
# ---------------------------------------------------------------------------


def _threading_pause() -> None:
    """A short, allocation-free pause without importing the time module."""
    import time as _time

    _time.sleep(0.01)


def _clamp_int(value: object, *, low: int, high: int, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(low, min(high, value))


def _parse_local_time(value: object) -> str:
    if not isinstance(value, str):
        raise BackupChainError("BACKUP_SCHEDULE_INVALID", "备份时间格式不正确")
    try:
        parsed = time.fromisoformat(value.strip())
    except ValueError as exc:
        raise BackupChainError(
            "BACKUP_SCHEDULE_INVALID", "备份时间格式不正确"
        ) from exc
    if parsed.second or parsed.microsecond:
        raise BackupChainError("BACKUP_SCHEDULE_INVALID", "备份时间不能包含秒")
    return f"{parsed.hour:02d}:{parsed.minute:02d}"


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc_text(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(init=False)
class BackupSchedule:
    """The teacher's persistent automatic-backup choice."""

    enabled: bool = False
    destination: str = "local"  # "local" | "webdav" | "nextcloud"
    folder_display: str = ""
    folder_key: str = ""
    # Absolute local folder path.  Host-private: it is persisted so the
    # schedule survives a restart, and it is never part of the display DTO
    # the page receives (that carries ``folder_display`` only).
    folder_path: str = ""
    local_time: str = "18:00"
    # The interval is counted in whole hours (teacher decision 2026-11-29).
    # A schedule record written by an earlier build only carries
    # ``interval_days``; it is migrated to ``interval_days * 24`` on read.  The
    # legacy ``interval_days`` name stays as a read/write compatibility view.
    interval_hours: int = DEFAULT_INTERVAL_HOURS
    encrypted: bool = True
    # Opt-in: carry the AI configuration and its provider key inside every
    # encrypted automatic point.  Only meaningful for an encrypted schedule;
    # the key is sealed with the schedule's own backup password, never the
    # WebDAV login and never in a plaintext package.
    include_ai_config: bool = False
    last_success_at: str | None = None
    last_success_name: str | None = None
    last_success_destination: str | None = None
    # When the newest full baseline of this series was written.  A manual full
    # point on the same destination becomes the next incremental's baseline.
    last_full_at: str | None = None
    # Opaque, non-secret identity of the current encryption policy.  It changes
    # whenever the teacher switches plaintext <-> encrypted or saves a new
    # scheduled password.  ``last_success_policy`` records the policy that the
    # last successful point was written under; a mismatch means the next run
    # cannot legitimately open that predecessor (a plaintext run cannot decrypt
    # an encrypted package, and a new password cannot open one sealed with the
    # old one), so the timer rebases with a fresh FULL point and keeps every
    # earlier point untouched.  It is a random token, never derived from the
    # password, so it can never leak key material.
    policy_generation: str = ""
    last_success_policy: str | None = None
    last_attempt_at: str | None = None
    # Consecutive failed automatic attempts and the earliest time the timer may
    # try again.  A failure therefore backs off instead of being retried on
    # every wake, and the reason stays visible to the teacher.
    failure_count: int = 0
    retry_after_at: str | None = None
    last_error: str | None = None
    # Bumped whenever the teacher changes the choice.  A scheduled worker that
    # started under an older revision must not write its result into the new
    # configuration (disable/change/retire races).
    revision: int = 0
    # Runtime-only: the "next due" stamp is derived, never stored, so a
    # changed clock or interval is applied at the next check.
    _lock: threading.RLock = field(
        default_factory=threading.RLock, init=False, repr=False, compare=False
    )

    def as_public(self) -> dict[str, Any]:
        """The DTO the page receives: no path, key, password or retry stamp."""
        return {
            "enabled": bool(self.enabled),
            "destination": self.destination,
            "local_time": self.local_time,
            "interval_hours": int(self.interval_hours),
            # Legacy mirror for an older reader; the hour value is authoritative.
            "interval_days": int(self.interval_hours) // 24 or 1,
            "folder_display": self.folder_display,
            "encrypted": bool(self.encrypted),
            "include_ai_config": bool(self.include_ai_config and self.encrypted),
            "last_success": self.last_success_at,
            "last_error": self.last_error,
        }

    def as_record(self) -> dict[str, Any]:
        return {
            "version": SCHEDULE_VERSION,
            "enabled": bool(self.enabled),
            "destination": self.destination,
            "folder_display": self.folder_display,
            "folder_key": self.folder_key,
            "folder_path": self.folder_path,
            "local_time": self.local_time,
            "interval_hours": int(self.interval_hours),
            "interval_days": int(self.interval_hours) // 24 or 1,
            "encrypted": bool(self.encrypted),
            "include_ai_config": bool(self.include_ai_config and self.encrypted),
            "last_success_at": self.last_success_at,
            "last_success_name": self.last_success_name,
            "last_success_destination": self.last_success_destination,
            "last_full_at": self.last_full_at,
            "policy_generation": self.policy_generation,
            "last_success_policy": self.last_success_policy,
            "last_attempt_at": self.last_attempt_at,
            "failure_count": int(self.failure_count),
            "retry_after_at": self.retry_after_at,
            "last_error": self.last_error,
            "revision": int(self.revision),
        }

    @classmethod
    def from_record(cls, raw: object) -> "BackupSchedule":
        data = raw if isinstance(raw, dict) else {}
        if data.get("version") != SCHEDULE_VERSION:
            raise BackupChainError(
                "BACKUP_SCHEDULE_INVALID", "备份计划记录版本不支持"
            )
        destination = data.get("destination")
        if destination not in ("local", "webdav", "nextcloud"):
            destination = "local"
        schedule = cls()
        schedule.enabled = data.get("enabled") is True
        schedule.destination = destination
        schedule.folder_display = str(data.get("folder_display") or "")[:200]
        schedule.folder_key = str(data.get("folder_key") or "")[:64]
        folder_path = data.get("folder_path")
        if isinstance(folder_path, str) and folder_path:
            candidate = Path(folder_path)
            if candidate.is_absolute():
                schedule.folder_path = str(candidate)
        schedule.local_time = _parse_local_time(data.get("local_time") or "18:00")
        # Hours are the current unit.  A record from an earlier build only has
        # ``interval_days``; migrate it (days × 24) exactly once.  The legacy
        # day field is derived from hours for backward compatibility.
        hours_raw = data.get("interval_hours")
        if isinstance(hours_raw, int) and not isinstance(hours_raw, bool):
            schedule.interval_hours = max(
                1, min(MAX_INTERVAL_HOURS, int(hours_raw))
            )
        else:
            migrated_days = _clamp_int(
                data.get("interval_days"),
                low=1,
                high=MAX_INTERVAL_DAYS,
                default=DEFAULT_INTERVAL_DAYS,
            )
            schedule.interval_hours = max(
                1, min(MAX_INTERVAL_HOURS, migrated_days * 24)
            )
        schedule.full_interval_days = _clamp_int(
            data.get("full_interval_days"),
            low=1,
            high=MAX_FULL_INTERVAL_DAYS,
            default=DEFAULT_FULL_INTERVAL_DAYS,
        )
        schedule.encrypted = data.get("encrypted") is not False
        # A legacy record simply has no field and stays off; a stale record
        # that asked for the key while plaintext is normalized to off.
        schedule.include_ai_config = (
            data.get("include_ai_config") is True and schedule.encrypted
        )
        schedule.last_success_at = (
            str(data["last_success_at"])
            if isinstance(data.get("last_success_at"), str)
            else None
        )
        schedule.last_success_name = (
            str(data["last_success_name"])
            if isinstance(data.get("last_success_name"), str)
            else None
        )
        schedule.last_success_destination = (
            str(data["last_success_destination"])
            if isinstance(data.get("last_success_destination"), str)
            else None
        )
        schedule.last_full_at = (
            str(data["last_full_at"])
            if isinstance(data.get("last_full_at"), str)
            else None
        )
        schedule.policy_generation = str(data.get("policy_generation") or "")[:64]
        schedule.last_success_policy = (
            str(data["last_success_policy"])
            if isinstance(data.get("last_success_policy"), str)
            else None
        )
        schedule.last_attempt_at = (
            str(data["last_attempt_at"])
            if isinstance(data.get("last_attempt_at"), str)
            else None
        )
        schedule.failure_count = _clamp_int(
            data.get("failure_count"), low=0, high=10_000, default=0
        )
        schedule.retry_after_at = (
            str(data["retry_after_at"])
            if isinstance(data.get("retry_after_at"), str)
            else None
        )
        schedule.revision = _clamp_int(
            data.get("revision"), low=0, high=2**31 - 1, default=0
        )
        schedule.last_error = (
            str(data["last_error"]) if isinstance(data.get("last_error"), str) else None
        )
        return schedule

    # -- decisions -------------------------------------------------------
    def __init__(
        self,
        *,
        enabled: bool = False,
        destination: str = "local",
        folder_display: str = "",
        folder_key: str = "",
        folder_path: str = "",
        local_time: str = "18:00",
        interval_hours: int | None = None,
        interval_days: int | None = None,
        encrypted: bool = True,
        include_ai_config: bool = False,
        last_success_at: str | None = None,
        last_success_name: str | None = None,
        last_success_destination: str | None = None,
        last_full_at: str | None = None,
        policy_generation: str = "",
        last_success_policy: str | None = None,
        last_attempt_at: str | None = None,
        failure_count: int = 0,
        retry_after_at: str | None = None,
        last_error: str | None = None,
        revision: int = 0,
    ) -> None:
        """Create a schedule; ``interval_days`` is a legacy alias for hours×24.

        The authoritative unit is whole hours.  A caller (or an older test)
        that passes ``interval_days`` gets ``interval_days * 24`` hours; when
        ``interval_hours`` is also given, the hour value wins.
        """
        self.enabled = bool(enabled)
        self.destination = destination
        self.folder_display = folder_display
        self.folder_key = folder_key
        self.folder_path = folder_path
        self.local_time = local_time
        if isinstance(interval_hours, int) and not isinstance(
            interval_hours, bool
        ) and interval_hours > 0:
            self.interval_hours = max(
                1, min(MAX_INTERVAL_HOURS, int(interval_hours))
            )
        elif isinstance(interval_days, int) and not isinstance(
            interval_days, bool
        ):
            self.interval_hours = max(
                1, min(MAX_INTERVAL_HOURS, max(1, int(interval_days)) * 24)
            )
        else:
            self.interval_hours = DEFAULT_INTERVAL_HOURS
        self.encrypted = bool(encrypted)
        self.include_ai_config = bool(include_ai_config) and self.encrypted
        self.last_success_at = last_success_at
        self.last_success_name = last_success_name
        self.last_success_destination = last_success_destination
        self.last_full_at = last_full_at
        self.policy_generation = policy_generation
        self.last_success_policy = last_success_policy
        self.last_attempt_at = last_attempt_at
        self.failure_count = failure_count
        self.retry_after_at = retry_after_at
        self.last_error = last_error
        self.revision = revision
        self._lock = threading.RLock()

    @property
    def interval_days(self) -> int:
        """Legacy view derived from hours (an older reader still understands it)."""
        return max(1, int(self.interval_hours) // 24 or 1)

    @interval_days.setter
    def interval_days(self, value: int) -> None:
        """Compatibility: assigning days sets hours (days × 24)."""
        try:
            days = int(value)
        except (TypeError, ValueError):
            return
        self.interval_hours = max(
            1, min(MAX_INTERVAL_HOURS, max(1, days) * 24)
        )

    def _local_time(self) -> time:
        hour, minute = (int(part) for part in self.local_time.split(":"))
        return time(hour=hour, minute=minute)

    def next_due_at(self, *, now: datetime | None = None) -> datetime | None:
        """The next configured slot after the last success.

        The interval is a whole number of hours.  Two anchors are preserved:

        * a sub-day interval (e.g. 2h, 6h) is counted exactly from the last
          successful point, so a success at 14:00 with 6h is next due at 20:00;
        * a whole-day interval (24h, 48h, ...) stays anchored to the teacher's
          ``local_time`` on the local calendar date ``days`` later, so a 24h
          plan set for 02:00 still runs at 02:00 every day instead of drifting
          with the clock time of the previous run.  A legacy ``interval_days``
          record migrates to whole days and keeps its old calendar behaviour.
        """
        last = _parse_utc_text(self.last_success_at)
        if last is None or not self.enabled:
            return None
        hours = max(1, int(self.interval_hours))
        if hours % 24 == 0:
            last_local = last.astimezone()
            due_date = last_local.date() + timedelta(days=hours // 24)
            due_local = datetime.combine(
                due_date, self._local_time(), tzinfo=last_local.tzinfo
            )
            return due_local.astimezone(timezone.utc)
        return last + timedelta(hours=hours)

    def plan_next(
        self, *, now: datetime | None = None
    ) -> dict[str, Any] | None:
        """Decide whether a scheduled run is due and which kind it is.

        Rules:
        - only while the application is open, checked by the host's timer;
        - every automatic point is a full backup (teacher decision
          2026-12-13: new incremental points are retired; existing full and
          incremental packages stay restorable and are never deleted);
        - every missed slot merges into exactly one catch-up run;
        - a failed attempt backs off instead of being retried on every wake.
        """
        if not self.enabled:
            return None
        moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        retry_at = _parse_utc_text(self.retry_after_at)
        if retry_at is not None and moment < retry_at:
            return None
        if self.last_success_at is None:
            return {"mode": "full", "reason": "first"}
        due = self.next_due_at(now=moment)
        if due is None or moment < due:
            return None
        overdue = moment - due
        # "Catch-up" means at least one whole interval was missed: more than
        # one pending slot merged into this single run.
        reason = (
            "catch_up"
            if overdue >= timedelta(hours=max(1, int(self.interval_hours)))
            else "due"
        )
        # The stored predecessor is irrelevant for a full point, so an
        # encryption-policy change no longer needs a separate rebase reason.
        return {"mode": "full", "reason": reason}

    def record_success(
        self,
        *,
        name: str,
        destination: str,
        full: bool,
        now: datetime | None = None,
    ) -> None:
        moment_text = _utc_text(now or datetime.now(timezone.utc))
        with self._lock:
            self.last_success_at = moment_text
            self.last_success_name = safe_package_name(name)
            self.last_success_destination = destination
            self.last_success_policy = self.policy_generation or None
            if full or self.last_full_at is None:
                self.last_full_at = moment_text
            self.last_error = None
            self.failure_count = 0
            self.retry_after_at = None

    def incremental_compatible(self) -> bool:
        """True only when the next incremental can open the last success.

        A point written under a different encryption policy — a plaintext
        switch over an encrypted predecessor, or a new password over one
        sealed with the old key — cannot be used as an incremental parent.
        The timer then rebases with a fresh FULL point; earlier points are
        never touched.
        """
        if self.last_success_at is None:
            return False
        return (self.last_success_policy or "") == (self.policy_generation or "")

    def record_failure(
        self,
        code: str,
        *,
        now: datetime | None = None,
        backoff_minutes: int | None = None,
    ) -> None:
        """Record one failed attempt and back off before the next retry.

        The first failure waits one poll-sized interval; each further
        consecutive failure doubles it, bounded to one day, so a persistent
        problem cannot turn every wake into another failing backup.
        """
        moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            self.last_attempt_at = _utc_text(moment)
            self.last_error = str(code or "BACKUP_FAILED")[:80]
            self.failure_count = min(10_000, int(self.failure_count) + 1)
            base = (
                int(backoff_minutes)
                if isinstance(backoff_minutes, int) and backoff_minutes > 0
                else max(1, min(60, int(self.interval_days) * 1))
            )
            delay = min(24 * 60, base * (2 ** min(self.failure_count - 1, 10)))
            self.retry_after_at = _utc_text(moment + timedelta(minutes=delay))


# One re-entrant lock shared by every ScheduleStore instance in this process.
# All reads (load) and atomic publishes (save) of the schedule record are
# serialized through it, so a reader's open handle never overlaps a writer's
# os.replace: within one process the timer tick, the settings page and the
# scheduled success/failure writers take turns instead of refusing each other
# with WinError 5.  It is re-entrant so maintenance_host can hold it across a
# whole read-modify-write (load -> guards -> record -> save) while the store
# methods acquire it again inside.  Lock order is one-directional: a host
# operation lock MAY be held on the outside while this lock is acquired on
# the inside (MaintenanceHost.retire takes self._lock first and then this
# lock to flip the retire flag), and taking THIS lock while the schedule
# lock is already held on the way back to a host lock is FORBIDDEN - never
# acquire any host operation lock while holding this one.  Joins, service
# shutdown and staging sweeps are never run inside this lock (retire keeps
# stop_schedule_worker and its cleanup outside the serialized flip).  Never
# wait on another thread's event while holding it.  Cross-process readers
# (an external scanner, for example) can still make one os.replace fail;
# the schedule save then attempts exactly one immediately guarded atomic
# re-issue of the very same publish (identity- and content-verified), and
# anything that cannot be proven keeps the original failure and stays
# visible to the caller.
SCHEDULE_STORE_LOCK = threading.RLock()


class ScheduleStore:
    """Persist the schedule record under a restricted local directory."""

    def __init__(self, credential_root: str | Path):
        root = Path(credential_root)
        if not root.is_absolute():
            raise BackupChainError(
                "BACKUP_SCHEDULE_INVALID", "备份计划存储根必须是绝对路径"
            )
        self.credential_root = root
        self.store_dir = root / STORE_DIR_NAME
        self.config_path = self.store_dir / SCHEDULE_FILE_NAME

    def load(self) -> BackupSchedule:
        """Read the record; a missing one is simply the disabled default.

        Writes use a temp file plus an atomic replace, so a reader either sees
        the old record or the new one.  The read runs under the shared
        schedule lock, so in this process it never holds the file open while
        a writer's atomic replace runs.  A transient sharing refusal on Windows
        is retried briefly instead of surfacing as an unreadable schedule,
        because the timer polls this file while the page may be saving it.
        """
        path = self.config_path
        last_error: OSError | None = None
        for _attempt in range(20):
            try:
                with SCHEDULE_STORE_LOCK:
                    if not path.is_file():
                        return BackupSchedule()
                    raw = path.read_bytes()
                last_error = None
                break
            except FileNotFoundError:
                return BackupSchedule()
            except OSError as exc:
                last_error = exc
                _threading_pause()
                continue
        if last_error is not None:
            raise BackupChainError(
                "BACKUP_SCHEDULE_UNREADABLE", "无法读取备份计划"
            ) from last_error
        if len(raw) > MAX_SCHEDULE_BYTES:
            raise BackupChainError(
                "BACKUP_SCHEDULE_UNREADABLE", "备份计划记录超过上限"
            )
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BackupChainError(
                "BACKUP_SCHEDULE_UNREADABLE", "备份计划记录格式不正确"
            ) from exc
        return BackupSchedule.from_record(data)

    def save(self, schedule: BackupSchedule) -> None:
        payload = json.dumps(
            schedule.as_record(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(payload) > MAX_SCHEDULE_BYTES:
            raise BackupChainError(
                "BACKUP_SCHEDULE_INVALID", "备份计划记录超过上限"
            )
        try:
            with SCHEDULE_STORE_LOCK:
                write_private_json(
                    self.config_path,
                    self.store_dir,
                    self.credential_root,
                    payload,
                    reissue=True,
                )
        except BackupChainError:
            raise
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise BackupChainError(
                "BACKUP_SCHEDULE_WRITE_FAILED", "无法保存备份计划"
            ) from exc


_LOGGER = logging.getLogger(__name__)


def _classify_regular(path: Path) -> tuple[str, os.stat_result | None]:
    """lstat a path WITHOUT following any reparse point.

    Returns ("absent", None) / ("unverifiable", None) / ("reparse", st) /
    ("not-regular", st) / ("present", st).  Never follows a junction or
    symlink, not even to read it.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "unverifiable", None
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & stat_m.FILE_ATTRIBUTE_REPARSE_POINT:
        return "reparse", st
    if not stat_m.S_ISREG(st.st_mode):
        return "not-regular", st
    return "present", st


def _verified_read(
    path: Path, owner_sid: str, label: str, limit: int
) -> bytes | None:
    """Read a file through the existing credentials protection.

    Uses ``credentials._open_verified_file`` (opened without following
    reparse points, sharing read-only) plus its handle verification
    (single-link regular file, restricted owner/DACL) and
    ``_read_file_bounded`` (hard size cap).  Returns None when anything
    cannot be proven - the caller must then keep the original failure and
    must not delete or re-issue anything.
    """
    from app.local import credentials

    try:
        handle = credentials._open_verified_file(path, owner_sid, label)
    except Exception:  # noqa: BLE001 - unverifiable, not a publish failure
        return None
    try:
        try:
            data = credentials._read_file_bounded(handle, label)
        except Exception:  # noqa: BLE001 - unverifiable
            return None
        if len(data) > limit:
            return None
        return data
    finally:
        credentials._kernel32.CloseHandle(handle)


# (st_ino, st_dev, st_size, st_nlink) of our own freshly written temp.
_TempKey = tuple[int, int, int, int]
# ("absent", None, None) / ("present", key5, sha256) / ("unverifiable", ...).
_TargetSnapshot = tuple[str, tuple[int, int, int, int, int] | None, str | None]


def _verify_temp_owned(
    temp_path: Path,
    temp_key: _TempKey,
    payload: bytes,
    owner_sid: str,
) -> bool:
    """True only when the temp path still holds our own private file.

    The same identity (inode, device, size, hard-link count, no reparse
    point) and the same payload byte-for-byte, read through the verified
    credentials handle (single link, restricted DACL).  Anything else -
    a swapped, mutated or unverifiable same-name file - is not ours and
    must never be deleted or published.
    """
    kind, st = _classify_regular(temp_path)
    if kind != "present":
        return False
    if (st.st_ino, st.st_dev, st.st_size, st.st_nlink) != temp_key:
        return False
    return (
        _verified_read(
            temp_path, owner_sid, "备份计划临时文件", len(payload)
        )
        == payload
    )


def _snapshot_for_reissue(
    temp_path: Path,
    path: Path,
    payload: bytes,
    owner_sid: str,
) -> tuple[_TempKey | None, _TargetSnapshot]:
    """Pre-publish snapshots taken after our temp file is written.

    A None temp key or an "unverifiable" target snapshot disables the
    re-issue (and the failure cleanup) entirely: without a proven baseline
    nothing may be deleted or re-published.  The bounded content read goes
    through the verified handle and never exceeds MAX_SCHEDULE_BYTES.
    """
    kind, st = _classify_regular(temp_path)
    if kind != "present" or st.st_size != len(payload):
        return None, ("unverifiable", None, None)
    temp_key: _TempKey = (st.st_ino, st.st_dev, st.st_size, st.st_nlink)
    tkind, tst = _classify_regular(path)
    if tkind == "absent":
        return temp_key, ("absent", None, None)
    if tkind != "present" or tst.st_size > MAX_SCHEDULE_BYTES:
        return temp_key, ("unverifiable", None, None)
    data = _verified_read(path, owner_sid, "备份计划记录", tst.st_size)
    if data is None:
        return temp_key, ("unverifiable", None, None)
    import hashlib as _hashlib

    snapshot: _TargetSnapshot = (
        "present",
        (tst.st_ino, tst.st_dev, tst.st_mtime_ns, tst.st_size, tst.st_nlink),
        _hashlib.sha256(data).hexdigest(),
    )
    return temp_key, snapshot


def _reissue_transient_replace(
    temp_path: Path,
    path: Path,
    payload: bytes,
    exc: OSError,
    temp_key: _TempKey,
    target_snapshot: _TargetSnapshot,
    owner_sid: str,
) -> bool:
    """One immediate, guarded re-issue of the same atomic replace.

    Windows can transiently refuse ``os.replace`` with winerror 5/32 right
    after a previous replace on the same path, even with no concurrent
    reader in this process.  Allowed only when every guard still holds:
    our temp is the very same private single-link regular file carrying
    the very same payload (verified handle), and the target is exactly the
    pre-publish snapshot - still absent (only if it was absent), or the
    same old file with the same identity and bounded-content digest.  A
    newcomer, a swapped or mutated temp, a replaced / rewritten / deleted /
    reparse / grown / unverifiable target, or a second refusal keeps the
    original error.  Exactly one fixed code is logged on success; no
    waiting, no loop, no rewrite, no ReplaceFileW, no ACL change.
    """
    if os.name != "nt":
        return False
    if getattr(exc, "winerror", None) not in (5, 32):
        return False
    if not _verify_temp_owned(temp_path, temp_key, payload, owner_sid):
        return False
    tkind, tst = _classify_regular(path)
    if target_snapshot[0] == "absent":
        if tkind != "absent":
            return False
    elif target_snapshot[0] == "present":
        if tkind != "present":
            return False
        current = (
            tst.st_ino,
            tst.st_dev,
            tst.st_mtime_ns,
            tst.st_size,
            tst.st_nlink,
        )
        if current != target_snapshot[1]:
            return False
        data = _verified_read(path, owner_sid, "备份计划记录", tst.st_size)
        if data is None:
            return False
        import hashlib as _hashlib

        if _hashlib.sha256(data).hexdigest() != target_snapshot[2]:
            return False
    else:
        return False
    try:
        os.replace(temp_path, path)
    except OSError:
        return False
    _LOGGER.warning("BACKUP_SCHEDULE_PUBLISH_REISSUED")
    return True


def write_private_json(
    path: Path,
    store_dir: Path,
    root: Path,
    payload: bytes,
    *,
    reissue: bool = False,
) -> None:
    """Create one restricted file through a verified directory handle.

    ``reissue`` (schedule store only) snapshots the temp and target
    identity and bounded content before the first atomic replace, allows
    exactly one immediately guarded re-issue of the same replace on a
    transient Windows refusal (winerror 5/32), and on failure removes the
    temp only when its ownership is still proven (our write succeeded, the
    identity baseline exists, and the same private file still carries our
    payload).  A write that never started (a same-name stranger occupied
    the CREATE_NEW slot) or a lost baseline leaves the same-name file
    untouched.  Other callers keep the plain behaviour with no extra
    stat or read.
    """
    from app.local import credentials

    owner_sid = credentials._validate_raw_aliases(path)
    credentials._ensure_unmanaged_parents(root)
    root_handle = credentials._ensure_managed_dir(root, owner_sid)
    try:
        dir_handle = credentials._ensure_managed_dir(store_dir, owner_sid)
    except BaseException:
        credentials._kernel32.CloseHandle(root_handle)
        raise
    temp_path = store_dir / f".tmp-{secrets.token_hex(8)}.json"
    moved = False
    written = False
    temp_key: _TempKey | None = None
    target_snapshot: _TargetSnapshot = ("unverifiable", None, None)
    try:
        _write_private_bytes(temp_path, payload, owner_sid, credentials)
        written = True
        if reissue:
            temp_key, target_snapshot = _snapshot_for_reissue(
                temp_path, path, payload, owner_sid
            )
        try:
            os.replace(temp_path, path)
        except OSError as exc:
            if not (
                reissue
                and temp_key is not None
                and _reissue_transient_replace(
                    temp_path,
                    path,
                    payload,
                    exc,
                    temp_key,
                    target_snapshot,
                    owner_sid,
                )
            ):
                raise
        moved = True
    finally:
        if not moved:
            if reissue:
                # Delete only what is provably ours: our write succeeded,
                # the identity baseline exists, and the same private file
                # still carries our payload.  A same-name stranger (the
                # CREATE_NEW slot was occupied, the baseline was lost, or
                # ownership is unproven) is never removed.
                if (
                    written
                    and temp_key is not None
                    and _verify_temp_owned(
                        temp_path, temp_key, payload, owner_sid
                    )
                ):
                    try:
                        temp_path.unlink()
                    except OSError:
                        # The system refused the removal: leave the file in
                        # place and keep the original error untouched.
                        pass
            else:
                try:
                    temp_path.unlink()
                except OSError:
                    pass
        credentials._kernel32.CloseHandle(dir_handle)
        credentials._kernel32.CloseHandle(root_handle)


def _write_private_bytes(path: Path, data: bytes, owner_sid, credentials) -> None:
    import ctypes

    sa = credentials._make_security_attributes(owner_sid)
    handle = credentials.INVALID_HANDLE_VALUE
    try:
        handle = credentials._kernel32.CreateFileW(
            str(path),
            credentials.GENERIC_WRITE,
            0,
            ctypes.byref(sa),
            credentials.CREATE_NEW,
            credentials.FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle == credentials.INVALID_HANDLE_VALUE:
            raise BackupChainError(
                "BACKUP_SCHEDULE_WRITE_FAILED", "无法创建备份计划临时文件"
            )
        view = memoryview(data)
        written_total = 0
        while written_total < len(view):
            chunk = bytes(view[written_total:])
            written = ctypes.c_ulong(0)
            if not credentials._kernel32.WriteFile(
                handle, chunk, len(chunk), ctypes.byref(written), None
            ):
                raise BackupChainError(
                    "BACKUP_SCHEDULE_WRITE_FAILED", "备份计划写入失败"
                )
            if written.value == 0:
                raise BackupChainError(
                    "BACKUP_SCHEDULE_WRITE_FAILED", "备份计划写入未完成"
                )
            written_total += written.value
        if not credentials._kernel32.FlushFileBuffers(handle):
            raise BackupChainError(
                "BACKUP_SCHEDULE_WRITE_FAILED", "备份计划刷盘失败"
            )
    finally:
        if handle != credentials.INVALID_HANDLE_VALUE:
            credentials._kernel32.CloseHandle(handle)
        credentials._free_sa(sa)


def folder_digest(folder: Path) -> str:
    """Stable non-secret folder key (never displayed, never a path copy)."""
    raw = str(Path(folder).resolve()).casefold().encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Series head record
# ---------------------------------------------------------------------------

SERIES_FILE_NAME = "backup-series.json"
SERIES_VERSION = 1
MAX_SERIES_BYTES = 256 * 1024


class SeriesStore:
    """Persist the last *successful* point of each series.

    The file records, per series key, only a safe package name plus its kind
    and destination.  It is never used to *prove* a file is valid: the host
    re-checks that the named file still exists in the series location and that
    it follows the naming contract.  A failed or only-partially-uploaded
    attempt never appears here, so it can never become a parent.
    """

    def __init__(self, credential_root: str | Path):
        root = Path(credential_root)
        if not root.is_absolute():
            raise BackupChainError(
                "BACKUP_SERIES_INVALID", "备份链记录根必须是绝对路径"
            )
        self.credential_root = root
        self.store_dir = root / STORE_DIR_NAME
        self.config_path = self.store_dir / SERIES_FILE_NAME

    def load(self) -> dict[str, dict[str, Any]]:
        path = self.config_path
        try:
            if not path.is_file():
                return {}
            raw = path.read_bytes()
        except OSError as exc:
            raise BackupChainError(
                "BACKUP_SERIES_UNREADABLE", "无法读取备份链记录"
            ) from exc
        if len(raw) > MAX_SERIES_BYTES:
            raise BackupChainError(
                "BACKUP_SERIES_UNREADABLE", "备份链记录超过上限"
            )
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BackupChainError(
                "BACKUP_SERIES_UNREADABLE", "备份链记录格式不正确"
            ) from exc
        if not isinstance(data, dict) or data.get("version") != SERIES_VERSION:
            raise BackupChainError(
                "BACKUP_SERIES_UNREADABLE", "备份链记录版本不支持"
            )
        series = data.get("series")
        if not isinstance(series, dict):
            raise BackupChainError(
                "BACKUP_SERIES_UNREADABLE", "备份链记录结构不正确"
            )
        cleaned: dict[str, dict[str, Any]] = {}
        for key, entry in series.items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not isinstance(name, str):
                continue
            try:
                safe_package_name(name)
            except BackupChainError:
                continue
            cleaned[key] = {
                "name": name,
                "kind": "full" if entry.get("kind") == "full" else "incremental",
                "destination": str(entry.get("destination") or "local"),
                "at": str(entry.get("at") or ""),
            }
        return cleaned

    def record(
        self,
        key: str,
        *,
        name: str,
        kind: str,
        destination: str,
        at: str,
    ) -> dict[str, dict[str, Any]]:
        series = self.load()
        series[key] = {
            "name": safe_package_name(name),
            "kind": "full" if kind == "full" else "incremental",
            "destination": destination,
            "at": at,
        }
        payload = json.dumps(
            {"version": SERIES_VERSION, "series": series},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(payload) > MAX_SERIES_BYTES:
            raise BackupChainError(
                "BACKUP_SERIES_INVALID", "备份链记录超过上限"
            )
        try:
            write_private_json(
                self.config_path, self.store_dir, self.credential_root, payload
            )
        except BackupChainError:
            raise
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise BackupChainError(
                "BACKUP_SERIES_WRITE_FAILED", "无法保存备份链记录"
            ) from exc
        return series


__all__ = [
    "BackupChainError",
    "BackupSchedule",
    "ChainPoint",
    "DEFAULT_FULL_INTERVAL_DAYS",
    "DEFAULT_INTERVAL_DAYS",
    "FINAL_PATTERN",
    "NAME_PREFIX",
    "SCHEDULE_FILE_NAME",
    "SCHEDULE_PATTERN",
    "SCHEDULE_PREFIX",
    "SERIES_FILE_NAME",
    "ScheduleStore",
    "SeriesStore",
    "folder_digest",
    "is_series_member",
    "is_local_package_name",
    "local_series_names",
    "resolve_chain",
    "safe_package_name",
    "safe_remote_name",
    "stamp_name",
]
