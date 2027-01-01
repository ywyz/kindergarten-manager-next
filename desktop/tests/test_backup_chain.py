"""Pure synthetic tests for the backup version chain and the schedule record.

Only temporary directories and in-memory fakes are used: no real teacher
folder, credential, DPAPI blob or WebDAV server is touched.  The chain tests
pin the safety rules (safe names, parent links, broken/cyclic chains) and the
schedule tests pin the timing rules the teacher chose: disabled by default, a
first full point, one merged catch-up run, and a periodic re-base.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time as clock
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest

import backup_chain as bc
import maintenance_host as mh


def snapshot_id(seed: int) -> str:
    return f"{seed:032x}"


STAMP = datetime(2026, 11, 28, 10, 30, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def test_stamp_name_and_safe_name_accept_only_series_names():
    name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(1), now=STAMP)
    assert name == f"kgm-backup-20261128T103000Z-{snapshot_id(1)}.kgmbackup"
    assert bc.safe_package_name(name) == name
    auto = bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(2), now=STAMP)
    assert bc.safe_package_name(auto) == auto
    assert bc.is_series_member(name, bc.NAME_PREFIX)
    assert not bc.is_series_member(auto, bc.NAME_PREFIX)
    assert bc.is_series_member(auto, bc.SCHEDULE_PREFIX)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "..",
        "sub/kgm-backup-20261128T103000Z-" + "a" * 32 + ".kgmbackup",
        "kgm-backup-20261128T103000Z-" + "a" * 32 + ".kgmbackup.exe",
        "kgm-backup-20261128T103000Z-" + "a" * 32 + ".kgmbackup\x00",
        "con",
        "trailing.kgmbackup ",
    ],
)
def test_safe_name_refuses_paths_and_foreign_names(value):
    with pytest.raises(bc.BackupChainError) as caught:
        bc.safe_package_name(value)
    assert caught.value.code == "BACKUP_CHAIN_NAME_INVALID"


@pytest.mark.parametrize(
    "value",
    [
        "kgm-backup-20261128T103000Z-nothex.kgmbackup",
        "kgm-backup-20261128T103000Z-" + "A" * 32 + ".kgmbackup",
        "teacher-notes.kgmbackup",
    ],
)
def test_safe_remote_name_keeps_the_strict_publication_pattern(value):
    """WebDAV names stay strictly the client's own immutable series names."""
    with pytest.raises(bc.BackupChainError) as caught:
        bc.safe_remote_name(value)
    assert caught.value.code == "BACKUP_CHAIN_NAME_INVALID"


@pytest.mark.parametrize(
    "value",
    [
        # The native save dialog's default name and a teacher's own rename.
        "kindergarten-backup.kgmbackup",
        "手动完整快照.kgmbackup",
        "2026年11月 完整备份.kgmbackup",
    ],
)
def test_local_names_allow_the_dialog_default_and_chinese_renames(value):
    assert bc.safe_package_name(value) == value
    assert bc.is_local_package_name(value) is True


def test_stamp_name_refuses_bad_snapshot_and_prefix():
    with pytest.raises(bc.BackupChainError):
        bc.stamp_name(bc.NAME_PREFIX, "not-hex")
    with pytest.raises(bc.BackupChainError):
        bc.stamp_name("kgm-evil-", snapshot_id(1))


def test_local_series_names_lists_only_this_series_newest_first(tmp_path):
    for seed, stamp in ((1, "20261128T100000Z"), (2, "20261128T113000Z")):
        (tmp_path / f"kgm-backup-{stamp}-{snapshot_id(seed)}.kgmbackup").write_bytes(
            b"x"
        )
    (tmp_path / f"kgm-auto-20261128T120000Z-{snapshot_id(3)}.kgmbackup").write_bytes(
        b"x"
    )
    (tmp_path / "teacher-notes.txt").write_bytes(b"x")
    names = bc.local_series_names(tmp_path, prefix=bc.NAME_PREFIX)
    assert names == [
        f"kgm-backup-20261128T113000Z-{snapshot_id(2)}.kgmbackup",
        f"kgm-backup-20261128T100000Z-{snapshot_id(1)}.kgmbackup",
    ]


# ---------------------------------------------------------------------------
# Chain resolution
# ---------------------------------------------------------------------------


def test_resolve_chain_counts_the_full_parent_against_the_limit():
    def read(name):
        number = int(name.split(".")[0])
        return {"parent_name": f"{number - 1}.kgmbackup"} if number else None

    assert len(bc.resolve_chain("2.kgmbackup", read_parent=read, max_depth=3)) == 3
    with pytest.raises(bc.BackupChainError) as refused:
        bc.resolve_chain("3.kgmbackup", read_parent=read, max_depth=3)
    assert refused.value.code == "BACKUP_CHAIN_TOO_LONG"


def test_resolve_chain_walks_to_full_baseline():
    full = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(1))
    once = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(2))
    twice = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(3))
    parents = {once: full, twice: once}

    def read_parent(name):
        parent = parents.get(name)
        return None if parent is None else {"parent_name": parent}

    chain = bc.resolve_chain(twice, read_parent=read_parent)
    assert [point.name for point in chain] == [full, once, twice]
    assert [point.incremental for point in chain] == [False, True, True]
    assert chain[-1].parent_name == once


def test_resolve_chain_refuses_missing_parent_and_cycle():
    full = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(1))
    delta = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(2))

    def missing_file(name):
        # A missing parent file is a read refusal, never "no parent".
        if name == full:
            raise bc.BackupChainError(
                "BACKUP_CHAIN_BROKEN", "前序版本已不存在"
            )
        return {"parent_name": full}

    with pytest.raises(bc.BackupChainError) as missing:
        bc.resolve_chain(delta, read_parent=missing_file)
    assert missing.value.code == "BACKUP_CHAIN_BROKEN"
    # A malformed link (no parent recorded) is also a broken chain.
    with pytest.raises(bc.BackupChainError) as no_parent:
        bc.resolve_chain(
            delta, read_parent=lambda name: {"parent_name": ""}
        )
    assert no_parent.value.code == "BACKUP_CHAIN_BROKEN"

    def cyclic(name):
        return {"parent_name": delta if name == delta else full}

    # A self-referencing tail must not loop forever.
    with pytest.raises(bc.BackupChainError) as loop:
        bc.resolve_chain(delta, read_parent=lambda name: {"parent_name": delta})
    assert loop.value.code == "BACKUP_CHAIN_CYCLE"

    with pytest.raises(bc.BackupChainError) as bad_name:
        bc.resolve_chain(
            delta, read_parent=lambda name: {"parent_name": "../escape.kgmbackup"}
        )
    assert bad_name.value.code == "BACKUP_CHAIN_NAME_INVALID"


# ---------------------------------------------------------------------------
# Series head record
# ---------------------------------------------------------------------------


def test_series_store_roundtrip_drops_untrusted_entries(tmp_path):
    store = bc.SeriesStore(tmp_path / "cred")
    name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(4), now=STAMP)
    store.record(
        "local:abc",
        name=name,
        kind="full",
        destination="local",
        at="2026-11-28T10:30:00Z",
    )
    loaded = store.load()
    assert loaded["local:abc"]["name"] == name
    assert loaded["local:abc"]["kind"] == "full"

    # A hand-edited record with a path or a foreign name is ignored on read.
    raw = json.loads(store.config_path.read_bytes().decode("utf-8"))
    raw["series"]["local:evil"] = {
        "name": "../../escape.kgmbackup",
        "kind": "full",
        "destination": "local",
    }
    raw["series"]["local:notes"] = {"name": "teacher-notes.txt"}
    store.config_path.write_bytes(
        json.dumps(raw, ensure_ascii=False).encode("utf-8")
    )
    reloaded = store.load()
    assert set(reloaded) == {"local:abc"}


def test_series_store_refuses_bad_version(tmp_path):
    store = bc.SeriesStore(tmp_path / "cred")
    store.store_dir.mkdir(parents=True)
    store.config_path.write_bytes(
        json.dumps({"version": 99, "series": {}}).encode("utf-8")
    )
    with pytest.raises(bc.BackupChainError) as caught:
        store.load()
    assert caught.value.code == "BACKUP_SERIES_UNREADABLE"


# ---------------------------------------------------------------------------
# Schedule rules
# ---------------------------------------------------------------------------


def test_schedule_defaults_to_disabled_and_plans_nothing():
    schedule = bc.BackupSchedule()
    assert schedule.enabled is False
    assert schedule.plan_next(now=STAMP) is None
    public = schedule.as_public()
    assert public["enabled"] is False
    assert public["interval_days"] == bc.DEFAULT_INTERVAL_DAYS
    assert "folder_path" not in public
    # Teacher decision 2026-11-28 22:00: no automatic full period is exposed
    # or honoured; later full points are teacher-triggered only.
    assert "full_interval_days" not in public


def test_first_enabled_run_is_an_immediate_full_point():
    schedule = bc.BackupSchedule(enabled=True, local_time="18:00")
    plan = schedule.plan_next(now=STAMP)
    assert plan == {"mode": "full", "reason": "first"}


def _local_stamp(day: int, hour: int = 14) -> datetime:
    """A local wall-clock moment for one calendar day of the fixture month."""
    naive = datetime(2026, 11, day, hour, 0, 0)
    return naive.astimezone()


def _slot(day_offset: int, hour: int = 14) -> datetime:
    """A local slot relative to today.

    Host-level tests run real worker threads whose success is recorded with the
    *real* clock, so their fixture times must be anchored to today rather than
    to a fixed calendar date.
    """
    base = datetime.now().astimezone()
    day = base.date() + timedelta(days=day_offset)
    return datetime.combine(
        day, time(hour=hour, minute=0), tzinfo=base.tzinfo
    )


def test_configured_interval_is_counted_in_local_calendar_days():
    """Regression: a 3-day interval recorded on Nov 10 at 14:00 is due on
    Nov 13 at 14:00 — never on the next day."""
    schedule = bc.BackupSchedule(
        enabled=True, local_time="14:00", interval_days=3
    )
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(20), now=STAMP),
        destination="local",
        full=True,
        now=_slot(0),
    )
    assert schedule.next_due_at() == _slot(3)
    # Same day and the next day are still too early.
    assert schedule.plan_next(now=_slot(0, 23)) is None
    assert schedule.plan_next(now=_slot(1)) is None
    # Just before the due moment: still nothing.
    assert schedule.plan_next(now=_slot(3, 13)) is None
    # At the due moment the run is due and it is a full point.
    assert schedule.plan_next(now=_slot(3)) == {
        "mode": "full",
        "reason": "due",
    }


def test_a_one_day_interval_is_due_at_the_configured_local_time():
    schedule = bc.BackupSchedule(
        enabled=True, local_time="14:00", interval_days=1
    )
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(21), now=STAMP),
        destination="local",
        full=True,
        now=_slot(0),
    )
    assert schedule.plan_next(now=_slot(0, 23)) is None
    assert schedule.plan_next(now=_local_stamp(11, 13)) is None
    assert schedule.plan_next(now=_slot(1)) is not None


def test_a_later_full_point_never_triggers_an_automatic_full():
    """Even a very old baseline keeps producing full points."""
    schedule = bc.BackupSchedule(
        enabled=True, local_time="14:00", interval_days=1
    )
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(22), now=STAMP),
        destination="local",
        full=True,
        now=_slot(-30),
    )
    for offset in (-25, -20, -10, 0):
        plan = schedule.plan_next(now=_slot(offset))
        assert plan is not None
        assert plan["mode"] == "full", (offset, plan)


def test_missed_slots_merge_into_one_catch_up_run():
    schedule = bc.BackupSchedule(
        enabled=True, local_time="14:00", interval_days=1
    )
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(23), now=STAMP),
        destination="local",
        full=True,
        now=_slot(0),
    )
    # Five missed days still yield exactly one run, marked as a catch-up.
    plan = schedule.plan_next(now=_slot(5))
    assert plan == {"mode": "full", "reason": "catch_up"}
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(24), now=STAMP),
        destination="local",
        full=False,
        now=_slot(5),
    )
    # After the catch-up the next check is quiet again.
    assert schedule.plan_next(now=_slot(5, 23)) is None


def test_a_failure_backs_off_instead_of_retrying_on_every_wake():
    schedule = bc.BackupSchedule(
        enabled=True, local_time="14:00", interval_days=1
    )
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(25), now=STAMP),
        destination="local",
        full=True,
        now=_slot(0),
    )
    assert schedule.plan_next(now=_slot(1)) is not None
    schedule.record_failure("BACKUP_TARGET_INVALID", now=_slot(1))
    # Immediately after the failure nothing is due, even though the slot is
    # still overdue: the first backoff is at least one minute.
    assert schedule.plan_next(now=_slot(1)) is None
    # After the backoff the overdue run is attempted again.
    assert schedule.plan_next(now=_slot(1, 15)) is not None
    schedule.record_failure("BACKUP_TARGET_INVALID", now=_slot(1, 15))
    # The second consecutive failure waits longer than the first.
    first_wait = bc._parse_utc_text(schedule.retry_after_at)
    assert first_wait is not None and first_wait > _slot(1, 15)
    # A later success clears the backoff entirely.
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(26), now=STAMP),
        destination="local",
        full=False,
        now=_slot(1, 20),
    )
    assert schedule.retry_after_at is None
    assert schedule.failure_count == 0


def test_schedule_store_roundtrip_keeps_choice_but_never_a_password(tmp_path):
    store = bc.ScheduleStore(tmp_path / "cred")
    folder = tmp_path / "backup-folder"
    folder.mkdir()
    schedule = bc.BackupSchedule()
    schedule.enabled = True
    schedule.destination = "local"
    schedule.folder_display = "backup-folder"
    schedule.folder_key = bc.folder_digest(folder)
    schedule.folder_path = str(folder)
    schedule.local_time = "07:30"
    schedule.interval_days = 2
    schedule.encrypted = True
    store.save(schedule)

    reloaded = store.load()
    assert reloaded.enabled is True
    assert reloaded.local_time == "07:30"
    assert reloaded.interval_days == 2
    assert reloaded.folder_path == str(folder)
    raw = store.config_path.read_bytes().decode("utf-8")
    assert "password" not in raw.lower()
    assert "secret" not in raw.lower()


def test_schedule_include_ai_config_roundtrip_defaults_off(tmp_path):
    store = bc.ScheduleStore(tmp_path / "cred")
    schedule = bc.BackupSchedule(
        enabled=True,
        destination="webdav",
        interval_hours=24,
        encrypted=True,
        include_ai_config=True,
    )
    store.save(schedule)
    reloaded = store.load()
    assert reloaded.include_ai_config is True
    assert reloaded.as_public()["include_ai_config"] is True
    raw = store.config_path.read_bytes().decode("utf-8")
    assert "sk-" not in raw
    assert "api_key" not in raw.lower()

    # An older record without the field is off, and a plaintext record never
    # reports a key opt-in even if a hand-edited file asks for one.
    store.config_path.write_bytes(
        json.dumps(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "encrypted": True,
            }
        ).encode("utf-8")
    )
    assert store.load().include_ai_config is False
    store.config_path.write_bytes(
        json.dumps(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "encrypted": False,
                "include_ai_config": True,
            }
        ).encode("utf-8")
    )
    legacy_plaintext = store.load()
    assert legacy_plaintext.include_ai_config is False
    assert legacy_plaintext.as_public()["include_ai_config"] is False


class FakeSnapshot:
    def __init__(self, path: Path):
        self.path = path
        self.snapshot_id = snapshot_id(9)
        self.size = Path(path).stat().st_size
        self.sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        self.manifest = {"created_at": "2026-11-28T10:30:00Z"}
        self.verified = True


class FakeService:
    def __init__(self):
        self.calls = []

    def create(self, output, *, password, cancel, progress=None):
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"full-package")
        self.calls.append({"output": target, "password": password})
        return FakeSnapshot(target)


class FakeIncremental:
    def __init__(self):
        self.calls = []

    def inspect_incremental(self, path):
        raw = Path(path).read_bytes()
        if not raw.startswith(b"DELTA"):
            return None
        return {
            "kind": "incremental",
            "encrypted": False,
            "parent_name": json.loads(raw[5:].decode("utf-8"))["parent_name"],
            "parent_identity": "",
            "current_identity": "",
            "mode": 1,
        }

    def create_incremental(
        self, service, parent_full, current_full, output, *, parent_name, password, cancel
    ):
        target = Path(output)
        target.write_bytes(
            b"DELTA" + json.dumps({"parent_name": parent_name}).encode("utf-8")
        )
        self.calls.append(
            {
                "parent_name": parent_name,
                "parent": Path(parent_full).name,
                "password": password,
            }
        )
        return {"created_at": "2026-11-28T11:00:00Z", "path": str(target)}

    def materialize_incremental(
        self, service, parent_full, delta, output, *, password=None, cancel=None
    ):
        Path(output).write_bytes(Path(parent_full).read_bytes())
        return {"path": str(output)}


class IdentityService(FakeService):
    """Writes a distinct identity so layer checks are meaningful."""

    def create(self, output, *, password, cancel, progress=None):
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"identity-{len(self.calls)}", encoding="utf-8")
        self.calls.append({"output": target, "password": password})
        return FakeSnapshot(target)


class FakeUpload:
    def __init__(
        self,
        name: str,
        verified: bool = True,
        *,
        size: int = 1,
        sha256: str = "0" * 64,
    ):
        self.name = name
        self.verified = verified
        self.size = size
        self.already_published = False
        self.proof_kind = "sha256"
        self.remote_sha256 = sha256
        self.remote_size = size
        self.proof_name = name


class FakeWebdavEndpoint:
    def __init__(self):
        self.url = "https://dav.example/dav/"
        self.username = "teacher"
        self.password = "secret"  # noqa: S105 - synthetic fixture value


class FakeWebdavStore:
    def __init__(self):
        self._endpoint = FakeWebdavEndpoint()

    def load(self):
        return self._endpoint

    def status(self):
        return {"configured": True, "url": self._endpoint.url}


class FakeWebdavClient:
    """Records exactly which local bytes were uploaded."""

    def __init__(self, uploads: dict[str, bytes] | None = None):
        self.uploads: dict[str, bytes] = uploads if uploads is not None else {}
        self.uploaded: list[tuple[str, bytes]] = []
        self.downloaded: list[str] = []

    def list_versions(self):
        sizes = dict(self.uploads)

        class Entry:
            def __init__(self, name, size):
                self.name = name
                self.size = size
                self.modified_at = None

        return [
            Entry(name, len(size) if isinstance(size, (bytes, bytearray)) else size)
            for name, size in sizes.items()
        ]

    def upload(self, package_path, snapshot_id, *, created_at=None, cancel=None, progress=None):
        data = Path(package_path).read_bytes()
        # Each publish needs its own immutable name, exactly like a real
        # server that never overwrites a final version.
        created = (
            datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            if isinstance(created_at, str)
            else STAMP
        )
        name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id, now=created)
        digest = hashlib.sha256(data).hexdigest()
        self.uploaded.append((name, data))
        self.uploads[name] = data
        return FakeUpload(name, size=len(data), sha256=digest)

    def download(self, name, destination, *, fd=None, cancel=None, progress=None):
        import os as _os

        data = self.uploads[name]
        self.downloaded.append(name)
        if fd is not None:
            with _os.fdopen(fd, "wb") as sink:
                sink.write(data)
        else:
            Path(destination).write_bytes(data)

        class Result:
            encrypted = True
            size = len(data)
            sha256 = hashlib.sha256(data).hexdigest()

        return Result()


class FakeIncrementalContainer:
    """A minimal but real-shaped incremental writer over raw bytes.

    Each delta records the *name* of the package it was built from, so a
    multi-layer chain resolves exactly as the real container would.
    """

    def __init__(self):
        self.calls = []
        self.identities: dict[str, str] = {}

    def _identity(self, path: Path) -> str:
        return self.identities.get(str(path), Path(path).read_text())

    def inspect_incremental(self, path):
        raw = Path(path).read_bytes()
        if not raw.startswith(b"DELTA"):
            return None
        meta = json.loads(raw[5:].decode("utf-8"))
        return {
            "kind": "incremental",
            "encrypted": False,
            "parent_name": meta["parent_name"],
            "parent_identity": meta["parent_identity"],
            "current_identity": meta["current_identity"],
            "mode": 1,
        }

    def create_incremental(
        self, service, parent_full, current_full, output, *, parent_name, password, cancel
    ):
        self.calls.append({"parent_name": parent_name, "output": Path(output)})
        payload = json.dumps(
            {
                "parent_name": parent_name,
                "parent_identity": Path(parent_full).read_text(),
                "current_identity": Path(current_full).read_text(),
            }
        ).encode("utf-8")
        Path(output).write_bytes(b"DELTA" + payload)
        return {
            "created_at": "2026-11-28T11:00:00Z",
            "parent_identity": Path(parent_full).read_text(),
            "current_identity": Path(current_full).read_text(),
        }

    def materialize_incremental(
        self, service, parent_full, delta, output, *, password=None, cancel=None
    ):
        meta = json.loads(Path(delta).read_bytes()[5:].decode("utf-8"))
        parent_text = Path(parent_full).read_text()
        # A synthetic chain records ``ident-<name>`` while the materialised
        # parent holds the previous step's identity text: accept either form
        # (the real container compares one canonical identity).
        expected = {
            parent_text,
            f"ident-{Path(parent_full).name}",
            f"ident-{Path(parent_full).stem}",
        }
        if meta["parent_identity"] not in expected:
            raise bc.BackupChainError(
                "BACKUP_PARENT_MISMATCH", "前序完整包与增量基线不一致"
            )
        Path(output).write_bytes(meta["current_identity"].encode("utf-8"))
        return {"path": str(output)}


class SyntheticChain:
    """Chain double keyed by the recorded parent *name*.

    The real container binds by an internal identity; these tests build their
    own files, and the host stages every layer under a ``layer-N`` name, so
    the parent name recorded in the delta is the stable link here.
    """

    def __init__(self):
        self.calls = []

    def inspect_incremental(self, path):
        raw = Path(path).read_bytes()
        if not raw.startswith(b"DELTA"):
            return None
        meta = json.loads(raw[5:].decode("utf-8"))
        return {
            "kind": "incremental",
            "encrypted": False,
            "parent_name": meta["parent_name"],
            "parent_identity": meta.get("parent_identity", ""),
            "current_identity": meta.get("current_identity", ""),
            "mode": 1,
        }

    def create_incremental(
        self, service, parent_full, current_full, output, *, parent_name, password, cancel
    ):
        self.calls.append({"parent_name": parent_name})
        _write_delta(Path(output), parent_name)
        return {"created_at": "2026-11-28T11:00:00Z"}

    def materialize_incremental(
        self, service, parent_full, delta, output, *, password=None, cancel=None
    ):
        # The host stages each layer under a generated name, so a delta's
        # recorded parent name is not the staged file name.  Structurally, a
        # non-delta parent is a full baseline and a delta parent is a chain
        # step; either way the result is a delta over that same link.
        parent_bytes = Path(parent_full).read_bytes()
        meta = json.loads(Path(delta).read_bytes()[5:].decode("utf-8"))
        link = (
            meta.get("parent_name")
            if parent_bytes.startswith(b"DELTA")
            else Path(parent_full).name
        )
        Path(output).write_bytes(
            b"DELTA"
            + json.dumps(
                {
                    "parent_name": link,
                    "parent_identity": "",
                    "current_identity": meta.get("current_identity", ""),
                }
            ).encode("utf-8")
        )
        return {"path": str(output)}


def _safe_webdav_relation(_context):
    return {"verdict": "safe_same_source", "reason": "chain-fixture-explicit"}


def build_webdav_host(tmp_path, *, service, incremental, uploads):
    import backup_schedule_secret

    client = FakeWebdavClient(uploads)
    host = mh.MaintenanceHost(
        backup_service=service,
        restore_core=None,
        schedule_store=bc.ScheduleStore(tmp_path / "cred"),
        schedule_secret_store=backup_schedule_secret.ScheduleSecretStore(
            tmp_path / "cred"
        ),
        webdav_store=FakeWebdavStore(),
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        incremental_module=incremental,
        webdav_relation_decider=_safe_webdav_relation,
    )
    host.webdav_list_versions()
    return host, client


def test_webdav_incremental_requests_now_publish_full_points(tmp_path):
    """2026-12-13: incremental creation is retired for every caller.

    A stale page or direct host call may still send ``backup_mode``
    ``incremental``; the host must publish a full package, never download an
    old chain and never call the incremental container writer.
    """
    service = IdentityService()
    incremental = FakeIncrementalContainer()
    uploads: dict[str, bytes] = {}
    host, client = build_webdav_host(
        tmp_path, service=service, incremental=incremental, uploads=uploads
    )
    for index in range(3):
        host.start_webdav_backup(
            request_id=f"dav-full-{index}",
            password=None,
            explicit_plaintext=True,
            backup_mode="full" if index == 0 else "incremental",
        )
        status = wait_phase(host, f"dav-full-{index}", {"completed", "error"})
        assert status["phase"] == "completed", status.get("error")
    assert len(client.uploaded) == 3
    assert all(not data.startswith(b"DELTA") for _name, data in client.uploaded)
    assert incremental.calls == []
    assert client.downloaded == []


def test_scheduled_success_persists_the_head_for_the_next_run(tmp_path):

    """Regression: a scheduled success must be recorded, or every wake starts
    another backup (15 full points were observed under a 75s poll)."""
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    host = build_host(tmp_path, service=service, incremental=FakeIncremental())
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "14:00",
            "interval_days": 1,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    first = host._run_schedule_tick(now=_slot(0))
    assert first == {"mode": "full", "reason": "first"}
    deadline = clock.monotonic() + 5.0
    while clock.monotonic() < deadline:
        current = bc.ScheduleStore(tmp_path / "cred").load()
        if current.last_success_at is not None:
            break
        clock.sleep(0.02)
    recorded = bc.ScheduleStore(tmp_path / "cred").load()
    assert recorded.last_success_at is not None, "scheduled success never recorded"
    assert recorded.last_success_destination == "local"
    assert recorded.last_success_name is not None
    # Immediately after the success the same slot is no longer due.
    assert host._run_schedule_tick(now=_slot(0, 23)) is None
    # The next day at the configured time is one full run.
    assert host._run_schedule_tick(now=_slot(1)) == {
        "mode": "full",
        "reason": "due",
    }


def test_restart_after_missed_slots_catches_up_exactly_once(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    host = build_host(tmp_path, service=service, incremental=FakeIncremental())
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "14:00",
            "interval_days": 1,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    host._run_schedule_tick(now=_slot(0))
    deadline = clock.monotonic() + 5.0
    while clock.monotonic() < deadline:
        if bc.ScheduleStore(tmp_path / "cred").load().last_success_at:
            break
        clock.sleep(0.02)
    # Simulate the application being closed for several days: only one
    # catch-up run may happen, and the next wake must be quiet.
    catch_up = host._run_schedule_tick(now=_slot(6))
    assert catch_up == {"mode": "full", "reason": "catch_up"}
    deadline = clock.monotonic() + 5.0
    recorded = None
    while clock.monotonic() < deadline:
        recorded = bc.ScheduleStore(tmp_path / "cred").load().last_success_name
        if recorded:
            break
        clock.sleep(0.02)
    assert recorded
    assert host._run_schedule_tick(now=_slot(6)) is None


def test_a_scheduled_full_run_does_not_need_the_incremental_module(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, service=IdentityService(), incremental=None)
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "14:00",
            "interval_days": 1,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    assert host._run_schedule_tick(now=_slot(0)) == {
        "mode": "full",
        "reason": "first",
    }
    deadline = clock.monotonic() + 5.0
    first_name = None
    while clock.monotonic() < deadline:
        first_name = bc.ScheduleStore(tmp_path / "cred").load().last_success_name
        if first_name:
            break
        clock.sleep(0.02)
    assert first_name
    # The retired incremental module is not required for later automatic
    # points: every run is a full package.
    assert host._run_schedule_tick(now=_slot(2)) == {
        "mode": "full",
        "reason": "catch_up",
    }
    deadline = clock.monotonic() + 5.0
    while clock.monotonic() < deadline:
        if bc.ScheduleStore(tmp_path / "cred").load().last_success_name != first_name:
            break
        clock.sleep(0.02)
    assert bc.ScheduleStore(tmp_path / "cred").load().last_success_name != first_name


def test_manual_full_and_scheduled_points_are_all_full(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    incremental = FakeIncremental()
    host = build_host(tmp_path, service=service, incremental=incremental)
    manual_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(31), now=STAMP)
    target_id = host.register_target(folder / manual_name, manual_name)["target_id"]
    host.start_backup(
        request_id="manual-full",
        target_id=target_id,
        password=None,
        explicit_plaintext=True,
        backup_mode="full",
    )
    assert wait_phase(host, "manual-full", {"completed"})["phase"] == "completed"
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "14:00",
            "interval_days": 1,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    assert host._run_schedule_tick(now=_slot(0)) == {
        "mode": "full",
        "reason": "first",
    }
    deadline = clock.monotonic() + 5.0
    first_name = None
    while clock.monotonic() < deadline:
        first_name = bc.ScheduleStore(tmp_path / "cred").load().last_success_name
        if first_name:
            break
        clock.sleep(0.02)
    assert first_name
    assert host._run_schedule_tick(now=_slot(3)) == {
        "mode": "full",
        "reason": "catch_up",
    }
    deadline = clock.monotonic() + 5.0
    while clock.monotonic() < deadline:
        current = bc.ScheduleStore(tmp_path / "cred").load().last_success_name
        if current and current != first_name:
            break
        clock.sleep(0.02)
    assert bc.ScheduleStore(tmp_path / "cred").load().last_success_name != first_name
    assert incremental.calls == []
    head = bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
    assert head["kind"] == "full"
    assert (folder / head["name"]).read_text(encoding="utf-8") != ""


def test_a_chinese_named_manual_full_point_is_kept_and_remains_full(tmp_path):
    """A teacher-renamed full point stays valid; new requests are full too."""
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    incremental = FakeIncremental()
    host = build_host(tmp_path, service=service, incremental=incremental)
    manual_name = "手动完整快照.kgmbackup"
    target_id = host.register_target(
        folder / manual_name, manual_name
    )["target_id"]
    host.start_backup(
        request_id="manual-cn-full",
        target_id=target_id,
        password=None,
        explicit_plaintext=True,
        backup_mode="full",
    )
    assert wait_phase(
        host, "manual-cn-full", {"completed", "error"}
    )["phase"] == "completed"
    recorded = bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
    assert recorded["name"] == manual_name
    assert recorded["kind"] == "full"

    # A stale incremental request creates another full package; the earlier
    # teacher-renamed point is never rewritten or removed.
    next_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(40), now=STAMP)
    next_id = host.register_target(folder / next_name, next_name)["target_id"]
    host.start_backup(
        request_id="manual-cn-inc",
        target_id=next_id,
        password=None,
        explicit_plaintext=True,
        backup_mode="incremental",
    )
    status = wait_phase(host, "manual-cn-inc", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert not (folder / next_name).read_bytes().startswith(b"DELTA")
    assert incremental.calls == []
    assert (folder / manual_name).is_file()
    assert bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]["kind"] == "full"


def test_repeated_incremental_requests_write_independent_full_packages(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    incremental = FakeIncremental()
    host = build_host(tmp_path, service=service, incremental=incremental)
    names = [
        bc.stamp_name(bc.NAME_PREFIX, snapshot_id(seed), now=STAMP)
        for seed in (41, 42, 43)
    ]
    for index, name in enumerate(names):
        target_id = host.register_target(folder / name, name)["target_id"]
        host.start_backup(
            request_id=f"full-{index}",
            target_id=target_id,
            password=None,
            explicit_plaintext=True,
            backup_mode="full" if index == 0 else "incremental",
        )
        status = wait_phase(host, f"full-{index}", {"completed", "error"})
        assert status["phase"] == "completed", (index, status)
    assert incremental.calls == []
    for name in names:
        assert (folder / name).is_file()
        assert not (folder / name).read_bytes().startswith(b"DELTA")
    head = bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
    assert head["kind"] == "full"
    assert head["name"] == names[-1]


def _write_delta(path: Path, parent_name: str) -> None:

    """Write a minimal container whose parent link (and identity) is explicit."""
    payload = json.dumps(
        {
            "parent_name": parent_name,
            "parent_identity": f"ident-{parent_name}",
            "current_identity": f"ident-{path.name}",
        }
    ).encode("utf-8")
    path.write_bytes(b"DELTA" + payload)



def test_chain_depth_reports_legacy_layers_beyond_thirty(tmp_path):
    """Old incremental chains stay measurable for restore bookkeeping."""
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, service=IdentityService(), incremental=None)
    host.incremental_module = SyntheticChain()
    assert mh.MAX_CHAIN_LAYERS > 366

    root_name = "kgm-backup-20260101T000000Z-" + "f" * 32 + ".kgmbackup"
    (folder / root_name).write_text("identity-root", encoding="utf-8")
    previous = root_name
    for index in range(40):
        name = "kgm-backup-202601%02dT000000Z-%032x.kgmbackup" % (
            (index % 28) + 1,
            400 + index,
        )
        _write_delta(folder / name, previous)
        previous = name
    # Depth 40 is well past the old temporary 30 limit and still accepted.
    assert host._chain_depth(folder, previous) == 40
    bc.SeriesStore(tmp_path / "cred").record(
        host._series_key(folder),
        name=previous,
        kind="incremental",
        destination="local",
        at="2026-11-28T10:30:00Z",
    )
    assert host._chain_depth(folder, previous) == 40


def test_rebuilding_a_long_chain_keeps_only_bounded_full_packages(tmp_path):
    """Regression: intermediates are released per layer, not accumulated.

    Eight synthetic layers used to leave six rebuilt full packages alive at
    once; the workspace must hold at most the current parent and its result.
    """
    folder = tmp_path / "resolution-must-not-matter"
    folder.mkdir()
    service = IdentityService()
    host = build_host(tmp_path, service=service, incremental=SyntheticChain())

    root_name = "kgm-backup-20261101T000000Z-" + "b" * 32 + ".kgmbackup"
    (folder / root_name).write_text("identity-root", encoding="utf-8")
    previous = root_name
    layer_names = [root_name]
    for index in range(8):
        name = (
            "kgm-backup-202611%02dT000000Z-%032x.kgmbackup"
            % (index + 2, 2000 + index)
        )
        _write_delta(folder / name, previous)
        layer_names.append(name)
        previous = name
    head = layer_names[-1]
    bc.SeriesStore(tmp_path / "cred").record(
        host._series_key(folder),
        name=head,
        kind="incremental",
        destination="local",
        at="2026-11-28T10:30:00Z",
    )

    from app.local import backup_fs

    work = backup_fs.PrivateWorkArea(
        host._incremental_work_root(), "bounded-check"
    )
    observed: list[int] = []
    original_materialize = host.incremental_module.materialize_incremental

    def counting_materialize(*args, **kwargs):
        # Count full packages still present *before* this layer is applied.
        fulls = [
            p
            for p in Path(work.path).iterdir()
            if p.is_file() and p.suffix == ".kgmbackup"
        ]
        observed.append(len(fulls))
        return original_materialize(*args, **kwargs)

    host.incremental_module.materialize_incremental = counting_materialize
    try:
        work.__enter__()
        rebuilt = host._local_materialize_chain(
            work,
            head,
            folder=folder,
            password=None,
            cancel=threading.Event(),
        )
        assert rebuilt.is_file()
        remaining = [
            p.name
            for p in Path(work.path).iterdir()
            if p.is_file() and p.suffix == ".kgmbackup"
        ]
        # Exactly the final rebuilt package survives in the workspace.
        assert remaining == [rebuilt.name]
    finally:
        work.cleanup()
    # Before each of the 8 applications, at most 3 files existed: the current
    # parent, its staged delta, and (from the second step on) nothing else.
    assert max(observed) <= 3, observed
    # The caller's own originals are untouched.
    assert (folder / root_name).is_file()
    assert (folder / head).is_file()


def test_wrong_password_on_an_encrypted_layer_keeps_the_selection(tmp_path):
    """A container auth failure maps to the password phase and is retryable."""
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, service=IdentityService(), incremental=None)
    # Use a real container double that raises the documented auth code.
    class AuthFailing:
        """The head is an encrypted delta over a full baseline on disk."""

        def __init__(self, parent: Path):
            self.parent = parent

        def inspect_incremental(self, path):
            if Path(path) == self.parent:
                return None  # the ancestor is an ordinary full package
            return {
                "kind": "incremental",
                "encrypted": True,
                "parent_name": self.parent.name,
                "parent_identity": "",
                "current_identity": "",
                "mode": 2,
            }

        def materialize_incremental(self, *args, **kwargs):
            raise bc.BackupChainError("BACKUP_AUTH_FAILED", "备份密码或认证失败")

    head = "kgm-backup-20261101T000000Z-" + "c" * 32 + ".kgmbackup"
    ancestor = "kgm-backup-20261101T000000Z-" + "d" * 32 + ".kgmbackup"
    (folder / ancestor).write_text("identity-ancestor", encoding="utf-8")
    _write_delta(folder / head, ancestor)
    host.incremental_module = AuthFailing(folder / ancestor)

    class FakeCore:
        def __init__(self):
            self.calls = 0

        def preview(self, path, password, *, operation_id, cancel, progress=None):
            self.calls += 1
            raise AssertionError("core must not be reached for a bad container")

        def cancel(self, operation_id):
            return {"state": "canceled", "accepted": True}

    host.restore_core = FakeCore()
    selection = host.register_selection(folder / head, head, True)
    host.start_restore_verify(
        request_id="bad-pw",
        selection_id=selection["selection_id"],
        password="wrong",
    )
    status = wait_phase(host, "bad-pw", {"password", "error", "preview"})
    assert status["phase"] == "password", status
    assert status["error"]["code"] == "WRONG_PASSWORD"
    # A refusal that never reached the core must not hold maintenance busy.
    assert host.has_active_operation() is False


class _LegacyChain:
    """Minimal legacy incremental reader that rebuilds to a full identity."""

    def inspect_incremental(self, path):
        raw = Path(path).read_bytes()
        if not raw.startswith(b"DELTA"):
            return None
        meta = json.loads(raw[5:].decode("utf-8"))
        return {
            "kind": "incremental",
            "encrypted": False,
            "parent_name": meta["parent_name"],
            "parent_identity": meta.get("parent_identity", ""),
            "current_identity": meta.get("current_identity", ""),
            "mode": 1,
        }

    def materialize_incremental(
        self, service, parent_full, delta, output, *, password=None, cancel=None
    ):
        meta = json.loads(Path(delta).read_bytes()[5:].decode("utf-8"))
        Path(output).write_bytes(meta["current_identity"].encode("utf-8"))
        return {"path": str(output)}


class _PreviewCore:
    def __init__(self):
        self.previewed: list[bytes] = []

    def preview(self, path, password, *, operation_id, cancel, progress):
        self.previewed.append(Path(path).read_bytes())
        return {"operation_id": operation_id, "preview_id": "preview-1"}

    def cancel(self, operation_id):
        return {"state": "canceled", "accepted": True}


def _legacy_webdav_chain(tmp_path, *, include_parent: bool):
    host, client = build_webdav_host(
        tmp_path,
        service=IdentityService(),
        incremental=_LegacyChain(),
        uploads={},
    )
    parent_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(80), now=STAMP)
    head_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(81), now=STAMP)
    if include_parent:
        client.uploads[parent_name] = b"identity-root"
    _write_delta_bytes(client.uploads, head_name, parent_name)
    core = _PreviewCore()
    host.restore_core = core
    return host, client, core, parent_name, head_name


def _write_delta_bytes(uploads: dict[str, bytes], name: str, parent_name: str):
    payload = json.dumps(
        {
            "parent_name": parent_name,
            "parent_identity": f"ident-{parent_name}",
            "current_identity": f"ident-{name}",
        }
    ).encode("utf-8")
    uploads[name] = b"DELTA" + payload


def test_webdav_legacy_incremental_chain_is_restored(tmp_path):
    host, client, core, _parent_name, head_name = _legacy_webdav_chain(
        tmp_path, include_parent=True
    )
    fingerprint = mh.MaintenanceHost._endpoint_fingerprint(host.webdav_store.load())
    host.start_webdav_download(
        request_id="legacy-dav-download",
        version_name=head_name,
        endpoint_fingerprint=fingerprint,
    )
    downloaded = wait_phase(host, "legacy-dav-download", {"downloaded"})
    selection = downloaded["selection"]
    assert selection["display_name"] == head_name
    host.start_restore_verify(
        request_id="legacy-dav-verify",
        selection_id=selection["selection_id"],
        password=None,
    )
    status = wait_phase(host, "legacy-dav-verify", {"preview", "error"})
    assert status["phase"] == "preview", status
    # The core saw the fully rebuilt full package, not the raw delta.
    assert core.previewed == [f"ident-{head_name}".encode("utf-8")]


def test_webdav_legacy_incremental_missing_parent_is_a_broken_chain(tmp_path):
    host, _client, core, _parent_name, head_name = _legacy_webdav_chain(
        tmp_path, include_parent=False
    )
    fingerprint = mh.MaintenanceHost._endpoint_fingerprint(host.webdav_store.load())
    host.start_webdav_download(
        request_id="legacy-dav-missing-download",
        version_name=head_name,
        endpoint_fingerprint=fingerprint,
    )
    downloaded = wait_phase(host, "legacy-dav-missing-download", {"downloaded"})
    selection = downloaded["selection"]
    host.start_restore_verify(
        request_id="legacy-dav-missing-verify",
        selection_id=selection["selection_id"],
        password=None,
    )
    status = wait_phase(host, "legacy-dav-missing-verify", {"preview", "error"})
    assert status["phase"] == "error", status
    assert status["error"]["code"] == "BACKUP_CHAIN_BROKEN"
    assert "前序备份" in status["error"]["message"]
    assert core.previewed == []


def test_schedule_store_refuses_an_impossible_local_time(tmp_path):

    """A stored schedule with an unparseable run time is rejected on load."""
    store = bc.ScheduleStore(tmp_path / "cred")
    store.store_dir.mkdir(parents=True)
    store.config_path.write_bytes(
        json.dumps(
            {
                "version": bc.SCHEDULE_VERSION,
                "enabled": True,
                "destination": "local",
                "local_time": "25:99",
            }
        ).encode("utf-8")
    )
    with pytest.raises(bc.BackupChainError) as caught:
        store.load()
    assert caught.value.code == "BACKUP_SCHEDULE_INVALID"


# ---------------------------------------------------------------------------
# Host wiring (fake engine, fake incremental module)
# ---------------------------------------------------------------------------


def wait_phase(host, request_id, phases, timeout=5.0):
    deadline = clock.monotonic() + timeout
    while clock.monotonic() < deadline:
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            status = result["status"]
            if status["phase"] in phases:
                return status
        clock.sleep(0.01)
    raise AssertionError(f"phase {phases} not reached for {request_id}")


# Hosts that may still own daemon workers.  Cleanup runs per test via the
# autouse fixture below, so a backup worker from one test can never write a
# diagnostics event into the next test's ring.
_started_hosts: list = []


def build_host(tmp_path, *, incremental=None, service=None):
    import backup_schedule_secret

    store = bc.ScheduleStore(tmp_path / "cred")
    host = mh.MaintenanceHost(
        backup_service=service or FakeService(),
        restore_core=None,
        schedule_store=store,
        schedule_secret_store=backup_schedule_secret.ScheduleSecretStore(
            tmp_path / "cred"
        ),
        incremental_module=incremental,
    )
    _started_hosts.append(host)
    return host


@pytest.fixture(autouse=True)
def _stop_host_workers():
    yield
    while _started_hosts:
        host = _started_hosts.pop()
        try:
            host.stop_schedule_worker(timeout=10.0)
        except Exception:  # noqa: BLE001 - cleanup only
            pass
        # Wait for daemon backup workers to finish so their diagnostics event
        # cannot land in the next test's freshly cleared ring.
        deadline = clock.monotonic() + 10.0
        while clock.monotonic() < deadline:
            with host._lock:  # noqa: SLF001 - test-only introspection
                busy = any(
                    op["phase"] not in mh._TERMINAL
                    for op in host._ops.values()
                )
            if not busy:
                break
            clock.sleep(0.01)


def test_incremental_request_on_an_empty_series_creates_a_full_point(tmp_path):
    """A stale incremental request writes the first full point."""
    folder = tmp_path / "target"
    folder.mkdir()
    service = FakeService()
    incremental = FakeIncremental()
    host = build_host(tmp_path, incremental=incremental, service=service)
    target = folder / bc.stamp_name(bc.NAME_PREFIX, snapshot_id(10), now=STAMP)
    registered = host.register_target(target, target.name)
    host.start_backup(
        request_id="inc-empty",
        target_id=registered["target_id"],
        password="pw",
        explicit_plaintext=False,
        backup_mode="incremental",
    )
    status = wait_phase(host, "inc-empty", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert service.calls and len(service.calls) == 1
    assert incremental.calls == []
    assert target.read_bytes() == b"full-package"
    notice = status["protection"]["display_text"]
    assert "备份文件" in notice
    head = bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
    assert head["kind"] == "full"


def test_incremental_request_with_a_recorded_head_still_creates_a_full_point(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    service = FakeService()
    incremental = FakeIncremental()
    host = build_host(tmp_path, incremental=incremental, service=service)

    full_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(11), now=STAMP)
    full_target = folder / full_name
    target_id = host.register_target(full_target, full_name)["target_id"]
    host.start_backup(
        request_id="full-1",
        target_id=target_id,
        password="pw",
        explicit_plaintext=False,
    )
    assert wait_phase(host, "full-1", {"completed"})["phase"] == "completed"

    inc_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(12), now=STAMP)
    inc_target = folder / inc_name
    inc_id = host.register_target(inc_target, inc_name)["target_id"]
    host.start_backup(
        request_id="inc-2",
        target_id=inc_id,
        password="pw",
        explicit_plaintext=False,
        backup_mode="incremental",
    )
    status = wait_phase(host, "inc-2", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert incremental.calls == []
    assert inc_target.read_bytes() == b"full-package"
    head = bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
    assert head["name"] == inc_name
    assert head["kind"] == "full"


def test_full_backup_does_not_require_the_incremental_module(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, incremental=None)
    target = folder / bc.stamp_name(bc.NAME_PREFIX, snapshot_id(15), now=STAMP)
    target_id = host.register_target(target, target.name)["target_id"]
    host.start_backup(
        request_id="full-no-inc",
        target_id=target_id,
        password="pw",
        explicit_plaintext=False,
        backup_mode="incremental",
    )
    status = wait_phase(host, "full-no-inc", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert target.read_bytes() == b"full-package"


def test_schedule_dto_is_display_safe_and_refuses_plaintext_without_ack(tmp_path):

    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path)
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]

    # A plaintext schedule without the acknowledgement is a refusal: the host
    # never writes a readable automatic backup silently.
    with pytest.raises(mh.MaintenanceHostError) as plain:
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": folder_id,
                "local_time": "18:00",
                "encrypted": False,
            }
        )
    assert plain.value.code == "PLAINTEXT_NOT_ACKNOWLEDGED"

    result = host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "18:00",
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    assert result["ok"] is True
    public = result["schedule"]
    assert public["enabled"] is True
    assert public["encrypted"] is False
    assert public["folder_display"] == "target"
    # The page never receives the private absolute path or the folder key.
    assert "folder_path" not in public
    assert "folder_key" not in public
    assert str(folder) not in json.dumps(public, ensure_ascii=False)


def test_schedule_requires_a_known_folder_and_a_password_for_encryption(tmp_path):
    host = build_host(tmp_path)
    with pytest.raises(mh.MaintenanceHostError) as unknown:
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": "no-such-folder",
                "encrypted": True,
            }
        )
    assert unknown.value.code == "BACKUP_SCHEDULE_FOLDER_UNKNOWN"

    folder = tmp_path / "target"
    folder.mkdir()
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    with pytest.raises(mh.MaintenanceHostError) as no_password:
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "local",
                "folder_id": folder_id,
                "encrypted": True,
            }
        )
    assert no_password.value.code == "BACKUP_SCHEDULE_PASSWORD_REQUIRED"


def test_scheduled_tick_is_deferred_while_a_manual_backup_runs(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    service = FakeService()
    host = build_host(tmp_path, service=service)
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    # Hold a manual backup inside the engine.
    gate = threading.Event()
    original = service.create

    def slow_create(*args, **kwargs):
        gate.wait(5.0)
        return original(*args, **kwargs)

    service.create = slow_create
    manual_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(16), now=STAMP)
    manual_target = folder / manual_name
    target_id = host.register_target(manual_target, manual_name)["target_id"]
    host.start_backup(
        request_id="manual-gate",
        target_id=target_id,
        password=None,
        explicit_plaintext=True,
    )
    # The due scheduled run must not race the manual one.
    assert host._run_schedule_tick(now=STAMP) is None
    gate.set()
    assert wait_phase(host, "manual-gate", {"completed"})["phase"] == "completed"


def test_scheduled_tick_starts_one_full_point_then_records_success(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    service = FakeService()
    host = build_host(tmp_path, service=service)
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "18:00",
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    plan = host._run_schedule_tick(now=STAMP)
    assert plan == {"mode": "full", "reason": "first"}
    deadline = clock.monotonic() + 5.0
    written = None
    while clock.monotonic() < deadline:
        names = bc.local_series_names(folder, prefix=bc.SCHEDULE_PREFIX)
        stored = bc.SeriesStore(tmp_path / "cred").load()
        if names and host._series_key(folder) in stored:
            written = names[0]
            break
        clock.sleep(0.02)
    assert written is not None
    head = bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
    assert head["name"] == written
    assert head["kind"] == "full"
    # The next tick on the same day has nothing to do.
    assert host._run_schedule_tick(now=STAMP + timedelta(minutes=10)) is None


def test_scheduled_webdav_opt_in_survives_edits_and_rebuilds_after_rotate(tmp_path):
    host = build_host(tmp_path)
    # Explicit test-double check evidence; the upload call itself is captured
    # below and no real network is used.
    webdav_client = FakeWebdavClient()
    host.webdav_store = FakeWebdavStore()
    host.webdav_client_factory = lambda _endpoint: webdav_client
    host.webdav_work_root = tmp_path / "webdav-work"
    host.webdav_relation_decider = _safe_webdav_relation
    host.webdav_list_versions()
    calls: list[dict] = []

    def fake_start_webdav(**kwargs):
        calls.append(kwargs)
        return {
            "request_id": kwargs["request_id"],
            "operation_id": f"webdav-op-{len(calls)}",
            "generation": len(calls),
        }

    host.start_webdav_backup = fake_start_webdav  # type: ignore[method-assign]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "webdav",
            "local_time": "18:00",
            "interval_hours": 6,
            "encrypted": True,
            "password": "schedule-pw-1",
            "include_ai_config": True,
        }
    )
    host.webdav_list_versions()
    public = host.get_backup_schedule()["schedule"]
    assert public["include_ai_config"] is True
    assert public["encrypted"] is True

    # First automatic point: a full package that opts in to the AI key, sealed
    # with the schedule's own backup password (never the WebDAV login).
    assert host._run_schedule_tick(now=STAMP) == {"mode": "full", "reason": "first"}
    assert calls[-1]["include_ai_config"] is True
    assert calls[-1]["password"] == "schedule-pw-1"

    # Record the successful full point exactly as the worker does, then the
    # next slot is an incremental that still carries a freshly sealed key.
    store = bc.ScheduleStore(tmp_path / "cred")
    schedule = store.load()
    schedule.record_success(
        name=bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(70), now=STAMP),
        destination="webdav",
        full=True,
        now=STAMP,
    )
    store.save(schedule)
    later = STAMP + timedelta(hours=7)
    assert host._run_schedule_tick(now=later)["mode"] == "full"
    assert calls[-1]["include_ai_config"] is True
    assert calls[-1]["backup_mode"] == "full"

    # Editing the interval (omitting the opt-in field) must preserve consent,
    # because the page only sends what the teacher currently sees.
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "webdav",
            "local_time": "18:00",
            "interval_hours": 12,
            "encrypted": True,
        }
    )
    host.webdav_list_versions()
    assert host.get_backup_schedule()["schedule"]["include_ai_config"] is True

    # Rotating the backup password keeps the opt-in; every run is full, so a
    # new key can never be paired with an old-password predecessor.
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "webdav",
            "local_time": "18:00",
            "interval_hours": 12,
            "encrypted": True,
            "password": "schedule-pw-2",
        }
    )
    host.webdav_list_versions()
    rotated = store.load()
    assert rotated.include_ai_config is True
    plan = host._run_schedule_tick(now=later + timedelta(hours=13))
    assert plan == {"mode": "full", "reason": "due"}
    assert calls[-1]["include_ai_config"] is True
    assert calls[-1]["password"] == "schedule-pw-2"

    # A restart reads the same persisted opt-in.
    assert bc.ScheduleStore(tmp_path / "cred").load().include_ai_config is True
    # A plaintext plan may never opt in.
    with pytest.raises(mh.MaintenanceHostError) as refused:
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "webdav",
                "local_time": "18:00",
                "interval_hours": 12,
                "encrypted": False,
                "explicit_plaintext": True,
                "include_ai_config": True,
            }
        )
    assert refused.value.code == "BACKUP_SCHEDULE_INVALID"
    # An encrypted opt-in with no stored password is refused before a run can
    # seal anything; it never falls back to the WebDAV login password.
    host.schedule_secret_store.clear()
    with pytest.raises(mh.MaintenanceHostError) as no_password:
        host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "webdav",
                "local_time": "18:00",
                "interval_hours": 12,
                "encrypted": True,
                "include_ai_config": True,
            }
        )
    assert no_password.value.code == "BACKUP_SCHEDULE_PASSWORD_REQUIRED"


def test_absent_optional_nextcloud_schedule_is_skipped_without_password_or_failure(tmp_path):
    import backup_schedule_secret

    host = build_host(tmp_path)
    store = bc.ScheduleStore(tmp_path / "cred")
    schedule = store.load()
    schedule.enabled = True
    schedule.destination = "nextcloud"
    schedule.interval_hours = 24
    schedule.encrypted = True
    schedule.policy_generation = "policy-nextcloud"
    store.save(schedule)
    secret_store = backup_schedule_secret.ScheduleSecretStore(tmp_path / "cred")
    secret_store.save("synthetic-schedule-pw")
    loads: list[int] = []
    original_load = secret_store.load

    def tracking_load():
        loads.append(1)
        return original_load()

    secret_store.load = tracking_load  # type: ignore[method-assign]
    host.schedule_secret_store = secret_store
    assert host.nextcloud_store is None
    schedule_before = store.config_path.read_bytes()
    secret_before = secret_store.secret_path.read_bytes()

    # Absent component: skip before reading the protected password, starting a
    # worker, or writing a failure/backoff into the persisted schedule.
    assert host._run_schedule_tick(now=STAMP) is None
    assert loads == []
    assert host._ops == {}
    assert store.config_path.read_bytes() == schedule_before
    assert secret_store.secret_path.read_bytes() == secret_before
    reloaded = store.load()
    assert reloaded.destination == "nextcloud"
    assert reloaded.enabled is True
    assert reloaded.failure_count == 0
    assert reloaded.last_error is None
    assert reloaded.retry_after_at is None
    assert original_load() == "synthetic-schedule-pw"

    # Once the component exists again the same stored plan is still eligible.
    host.nextcloud_store = object()
    calls: list[dict] = []

    def fake_start_nextcloud(**kwargs):
        calls.append(kwargs)
        return {
            "request_id": kwargs["request_id"],
            "operation_id": "nextcloud-scheduled-op",
            "generation": 1,
        }

    host.start_nextcloud_backup = fake_start_nextcloud  # type: ignore[method-assign]
    assert host._run_schedule_tick(now=STAMP) == {"mode": "full", "reason": "first"}
    assert calls and calls[-1]["password"] == "synthetic-schedule-pw"


def test_schedule_worker_thread_stops_on_retire(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path)
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    assert host.start_schedule_worker(poll_seconds=5.0) is True
    thread = host._schedule_thread
    assert thread is not None and thread.is_alive()
    host.retire()
    assert host.stop_schedule_worker(timeout=10.0) is True
    assert not thread.is_alive()
    # A retired host starts nothing further.
    assert host._run_schedule_tick(now=STAMP) is None


def test_real_schedule_load_reader_holds_schedule_lock_during_success_save(tmp_path):
    """A real ScheduleStore.load reader holding the file must exclude the
    success save (no WinError 5); the reader sees the old value and the
    second completed package records its own success point afterwards."""
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, incremental=FakeIncremental())
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "14:00",
            "interval_days": 1,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    first_plan = host._run_schedule_tick(now=_slot(0))
    assert first_plan == {"mode": "full", "reason": "first"}
    with host._lock:
        first_ops = [op for op in host._ops.values() if op.get("_scheduled")]
    assert len(first_ops) == 1, first_ops
    first_request_id = first_ops[0]["request_id"]
    first_status = wait_phase(
        host, first_request_id, {"completed", "error"}, timeout=5.0
    )
    assert first_status["phase"] == "completed", first_status
    store = host.schedule_store
    assert store is not None
    first_schedule = store.load()
    first_name = first_schedule.last_success_name
    assert first_name is not None
    first_packages = {item.name for item in folder.iterdir() if item.is_file()}
    assert first_packages == {first_name}, first_packages
    reader_local = threading.local()
    reader_entered = threading.Event()
    release_reader = threading.Event()
    replace_attempted = threading.Event()
    second_entry = threading.Event()
    record_done = threading.Event()
    reader_state = {}
    reader_result = {}
    reader_errors = []
    replace_failures = []
    replace_attempts = []
    record_errors = []
    original_read_bytes = Path.read_bytes
    original_replace = os.replace
    original_record = host._record_scheduled_success
    record_calls = []

    def held_read_bytes(self):
        if (
            getattr(reader_local, "hold_schedule_read", False)
            and Path(self) == store.config_path
        ):
            handle = open(self, "rb")
            try:
                data = handle.read()
                reader_state["raw"] = data
                reader_entered.set()
                if not release_reader.wait(5.0):
                    raise AssertionError("test did not release the schedule reader")
                return data
            finally:
                handle.close()
        return original_read_bytes(self)
    def observed_replace(src, dst):
        if Path(dst) == store.config_path:
            replace_attempts.append(Path(src).name)
            try:
                result = original_replace(src, dst)
            except OSError as exc:
                replace_failures.append(exc)
                replace_attempted.set()
                raise
            replace_attempted.set()
            return result
        return original_replace(src, dst)

    def observed_record_success(name, **kwargs):
        record_calls.append(name)
        if len(record_calls) == 1:
            second_entry.set()
            if not reader_entered.wait(5.0):
                record_errors.append(
                    AssertionError("reader did not enter ScheduleStore.load")
                )
                return
        try:
            return original_record(name, **kwargs)
        finally:
            if len(record_calls) == 1:
                record_done.set()

    def reader():
        reader_local.hold_schedule_read = True
        try:
            loaded = bc.ScheduleStore(tmp_path / "cred").load()
            reader_result["last_success_name"] = loaded.last_success_name
            reader_result["revision"] = loaded.revision
        except Exception as exc:  # pragma: no cover - test evidence
            reader_errors.append(exc)

    reader_thread = threading.Thread(target=reader, daemon=True)
    Path.read_bytes = held_read_bytes
    os.replace = observed_replace
    host._record_scheduled_success = observed_record_success
    attempted_before_release = None
    status = None
    try:
        second_plan = host._run_schedule_tick(now=_slot(1))
        assert second_plan is not None and second_plan["mode"] == "full"
        with host._lock:
            scheduled_ops = [
                op for op in host._ops.values()
                if op.get("_scheduled") and op["kind"] == "backup"
            ]
        second_ops = [op for op in scheduled_ops if op["request_id"] != first_request_id]
        assert len(second_ops) == 1, second_ops
        second_request_id = second_ops[0]["request_id"]
        assert second_entry.wait(5.0), "second success writeback entry not reached"
        reader_thread.start()
        assert reader_entered.wait(5.0), "reader did not enter ScheduleStore.load"
        attempted_before_release = replace_attempted.wait(timeout=2.0)
        release_reader.set()
        reader_thread.join(timeout=3.0)
        status = wait_phase(
            host, second_request_id, {"completed", "error"}, timeout=5.0
        )
        assert record_done.wait(5.0), "second success writeback did not finish"
    finally:
        release_reader.set()
        if reader_thread.is_alive():
            reader_thread.join(timeout=2.0)
        os.replace = original_replace
        Path.read_bytes = original_read_bytes
        host._record_scheduled_success = original_record
    assert not record_errors, record_errors
    assert not reader_errors, reader_errors
    assert not reader_thread.is_alive(), "schedule reader thread did not finish"
    assert status is not None and status["phase"] == "completed", status
    assert record_done.is_set(), "second success writeback never completed"
    assert replace_attempted.is_set(), "success save never attempted atomic replace"
    assert not replace_failures, [
        f"{getattr(exc, 'winerror', None)}:{exc}" for exc in replace_failures
    ]
    assert attempted_before_release is False, (
        "a schedule replace was attempted while the real ScheduleStore.load "
        "reader held the file",
        replace_attempts,
    )
    assert reader_result.get("last_success_name") == first_name, reader_result
    assert reader_result.get("revision") == first_schedule.revision
    after_packages = {item.name for item in folder.iterdir() if item.is_file()}
    new_packages = sorted(after_packages - first_packages)
    assert len(new_packages) == 1, (first_packages, after_packages)
    final = store.load()
    assert final.last_success_name == new_packages[0], (
        final.last_success_name,
        new_packages,
    )
    assert final.last_success_at is not None
    assert final.revision == first_schedule.revision
    assert not list(store.store_dir.glob(".tmp-*.json"))

def test_paused_old_success_writer_serializes_with_new_disabled_revision(tmp_path, caplog):
    """A settings update racing an in-flight success save must not be
    overwritten by the old revision: fixed order is old success first, then
    rev2 disabled, with no BACKUP_SCHEDULE_WRITE_FAILED."""
    import logging

    caplog.set_level(logging.WARNING)
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path)
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(
        {
            "enabled": True,
            "destination": "local",
            "folder_id": folder_id,
            "local_time": "14:00",
            "interval_days": 1,
            "encrypted": False,
            "explicit_plaintext": True,
        }
    )
    store = host.schedule_store
    assert store is not None
    initial = store.load()
    assert initial.enabled is True and initial.revision == 1
    old_name = bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(77), now=STAMP)
    old_at_save = threading.Event()
    release_worker = threading.Event()
    editor_done = threading.Event()
    real_save = store.save
    calls = []
    saved = []
    def gated_save(schedule):
        calls.append(
            (int(schedule.revision), bool(schedule.enabled), schedule.last_success_name)
        )
        if (
            schedule.enabled
            and int(schedule.revision) == 1
            and schedule.last_success_name == old_name
        ):
            if not old_at_save.is_set():
                old_at_save.set()
                if not release_worker.wait(5.0):
                    raise AssertionError("test did not release the old success writer")
        result = real_save(schedule)
        saved.append(
            (int(schedule.revision), bool(schedule.enabled), schedule.last_success_name)
        )
        return result

    store.save = gated_save
    worker_errors = []
    editor_errors = []

    def old_writeback():
        try:
            host._record_scheduled_success(
                old_name, destination="local", full=True, revision=1
            )
        except Exception as exc:  # pragma: no cover - test evidence
            worker_errors.append(exc)

    def editor():
        try:
            host.set_backup_schedule(
                {
                    "enabled": False,
                    "destination": "local",
                    "folder_id": folder_id,
                    "local_time": "14:00",
                    "interval_days": 1,
                    "encrypted": False,
                    "explicit_plaintext": True,
                }
            )
        except Exception as exc:  # pragma: no cover - test evidence
            editor_errors.append(exc)
        finally:
            editor_done.set()

    worker = threading.Thread(target=old_writeback, daemon=True)
    editor_thread = threading.Thread(target=editor, daemon=True)
    editor_completed_before_release = None
    try:
        worker.start()
        assert old_at_save.wait(5.0), "old success writer did not reach the save gate"
        editor_thread.start()
        editor_completed_before_release = editor_done.wait(timeout=2.0)
        release_worker.set()
        worker.join(timeout=5.0)
        editor_thread.join(timeout=5.0)
    finally:
        release_worker.set()
        for thread in (worker, editor_thread):
            if thread.is_alive():
                thread.join(timeout=2.0)
        store.save = real_save
    assert not worker.is_alive(), "old success writer did not finish"
    assert not editor_thread.is_alive(), "settings editor did not finish"
    assert not worker_errors, worker_errors
    assert not editor_errors, editor_errors
    assert "BACKUP_SCHEDULE_WRITE_FAILED" not in caplog.text, caplog.text
    assert len(saved) >= 2, saved
    assert saved[-1][0] == 2 and saved[-1][1] is False, saved
    final = store.load()
    assert final.enabled is False, "old revision overwrote disabled rev2"
    assert final.revision == 2, final.revision
    late_name = bc.stamp_name(bc.SCHEDULE_PREFIX, snapshot_id(78), now=STAMP)
    before_late = store.load()
    host._record_scheduled_success(
        late_name, destination="local", full=True, revision=1
    )
    after_late = store.load()
    assert after_late.enabled is False
    assert after_late.revision == 2
    assert after_late.last_success_name == before_late.last_success_name
    assert after_late.last_success_name != late_name
    assert editor_completed_before_release is False, (
        "settings update completed while the old success writer was paused"
    )

# ---------------------------------------------------------------------------
# G2 schedule atomic publication regressions (scheduletwo)
# ---------------------------------------------------------------------------


def _schedtwo_schedule_payload(folder_id, *, local_time="14:00"):
    return {
        "enabled": True,
        "destination": "local",
        "folder_id": folder_id,
        "local_time": local_time,
        "interval_days": 1,
        "encrypted": False,
        "explicit_plaintext": True,
    }


def _schedtwo_folder_files(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}


def _schedtwo_start_tick(host, now):
    with host._lock:
        before = {op["request_id"] for op in host._ops.values()}
    plan = host._run_schedule_tick(now=now)
    assert plan is not None and plan["mode"] == "full", plan
    with host._lock:
        started = [
            op for op in host._ops.values()
            if op.get("_scheduled") and op["kind"] == "backup"
            and op["request_id"] not in before
        ]
    assert len(started) == 1, started
    request_id = started[0]["request_id"]
    status = wait_phase(host, request_id, {"completed", "error"}, timeout=5.0)
    assert status["phase"] == "completed", status
    return request_id
def _schedtwo_setup_with_success(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, incremental=FakeIncremental())
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(_schedtwo_schedule_payload(folder_id))
    first_request_id = _schedtwo_start_tick(host, _slot(0))
    store = host.schedule_store
    assert store is not None
    first = store.load()
    assert first.enabled is True and first.revision == 1, first
    assert first.last_success_name is not None and first.last_success_at is not None
    packages = _schedtwo_folder_files(folder)
    assert sorted(packages) == [first.last_success_name], (
        packages, first.last_success_name)
    assert packages[first.last_success_name] == b"full-package"
    return folder, folder_id, host, store, first, packages, first_request_id
class _SchedtwoReplaceProbe:
    def __init__(self, store, *, winerror, fail_mode):
        assert fail_mode in ("once", "always")
        self.store = store
        self.winerror = winerror
        self.fail_mode = fail_mode
        self.attempts = []
        self.snapshots = []
        self.other_destinations = []
        self.first_refusal = threading.Event()
        self.original = None

    def __enter__(self):
        self.original = os.replace
        os.replace = self._replace
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.original is not None:
            os.replace = self.original
        return False

    def _failure(self, src, dst):
        if self.winerror == 5:
            return OSError(13, "Access is denied", src, 5, dst)
        if self.winerror == 32:
            return OSError(
                13,
                "The process cannot access the file because it is being used by another process",
                src,
                32,
                dst,
            )
        return OSError(22, "The parameter is incorrect", src, self.winerror, dst)
    def _replace(self, src, dst):
        src_path = Path(src)
        dst_path = Path(dst)
        if dst_path != self.store.config_path:
            self.other_destinations.append(str(dst_path))
            return self.original(src, dst)
        attempt = len(self.attempts) + 1
        self.attempts.append(attempt)
        src_exists = src_path.is_file()
        dst_exists = dst_path.is_file()
        self.snapshots.append({
            "attempt": attempt,
            "src_name": src_path.name,
            "src_same_parent": src_path.parent == dst_path.parent,
            "src_inside_store": src_path.parent == self.store.store_dir,
            "src_exists": src_exists,
            "dst_exists": dst_exists,
            "src_bytes": src_path.read_bytes() if src_exists else None,
            "dst_bytes": dst_path.read_bytes() if dst_exists else None,
        })
        should_fail = self.fail_mode == "always" or attempt == 1
        if should_fail:
            self.first_refusal.set()
            raise self._failure(str(src_path), str(dst_path))
        return self.original(src, dst)


def _schedtwo_assert_refused_publication(probe, old_raw):
    assert probe.snapshots, "schedule atomic publication was never attempted"
    for snap in probe.snapshots:
        assert snap["src_same_parent"] and snap["src_inside_store"], snap
        assert snap["src_exists"] and snap["dst_exists"], snap
        assert snap["dst_bytes"] == old_raw, (
            "refused publication changed the destination", snap)
        assert snap["src_bytes"] is not None and snap["src_bytes"] != old_raw, snap
        record = json.loads(snap["src_bytes"].decode("utf-8"))
        assert isinstance(record, dict), record

@pytest.mark.parametrize("winerror", [5, 32])
def test_schedule_atomic_publish_transient_rejection_once_recovers_editor_revision_and_success_point(
    tmp_path, caplog, winerror
):
    import logging

    caplog.set_level(logging.WARNING)
    folder, folder_id, host, store, first, packages, _rid = (
        _schedtwo_setup_with_success(tmp_path)
    )
    old_raw = store.config_path.read_bytes()
    foreign = folder / "unrelated-sentinel.bin"
    foreign.write_bytes(b"keep")
    outside = tmp_path / "outside-sentinel.bin"
    outside.write_bytes(b"keep-outside")
    caplog.clear()
    with _SchedtwoReplaceProbe(store, winerror=winerror, fail_mode="once") as probe:
        failure = None
        try:
            host.set_backup_schedule(
                _schedtwo_schedule_payload(folder_id, local_time="15:00")
            )
        except Exception as exc:  # noqa: BLE001 - first failure evidence
            failure = exc
    assert probe.first_refusal.is_set(), "atomic replace was never attempted"
    assert failure is None, (failure, probe.snapshots)
    assert len(probe.snapshots) >= 2, probe.snapshots
    _schedtwo_assert_refused_publication(probe, old_raw)
    assert not probe.other_destinations, probe.other_destinations
    source_record = json.loads(probe.snapshots[0]["src_bytes"].decode("utf-8"))
    assert source_record["revision"] == 2, source_record
    assert source_record["local_time"] == "15:00", source_record
    assert source_record["enabled"] is True, source_record
    assert source_record["last_success_name"] == first.last_success_name, source_record
    assert source_record["last_success_at"] == first.last_success_at, source_record
    final = store.load()
    assert final.revision == 2 and final.local_time == "15:00", final
    assert final.enabled is True, final
    assert final.last_success_name == first.last_success_name, final
    assert final.last_success_at == first.last_success_at, final
    assert store.config_path.read_bytes() == probe.snapshots[0]["src_bytes"]
    assert not list(store.store_dir.glob(".tmp-*.json"))
    assert _schedtwo_folder_files(folder) == {
        **packages, foreign.name: b"keep"}
    assert outside.read_bytes() == b"keep-outside"
    assert "BACKUP_SCHEDULE_WRITE_FAILED" not in caplog.text, caplog.text

@pytest.mark.parametrize("winerror", [5, 32])
def test_schedule_atomic_publish_transient_rejection_once_recovers_success_writer_point(
    tmp_path, caplog, winerror
):
    import logging

    caplog.set_level(logging.WARNING)
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, incremental=FakeIncremental())
    folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
    host.set_backup_schedule(_schedtwo_schedule_payload(folder_id))
    store = host.schedule_store
    assert store is not None
    old_raw = store.config_path.read_bytes()
    outside = tmp_path / "outside-sentinel.bin"
    outside.write_bytes(b"keep-outside")
    caplog.clear()
    with _SchedtwoReplaceProbe(store, winerror=winerror, fail_mode="once") as probe:
        _schedtwo_start_tick(host, _slot(0))
    assert probe.first_refusal.wait(5.0), (
        "success writer did not attempt schedule atomic publish")
    assert len(probe.snapshots) >= 2, (probe.snapshots, caplog.text)
    _schedtwo_assert_refused_publication(probe, old_raw)
    source_record = json.loads(probe.snapshots[0]["src_bytes"].decode("utf-8"))
    packages = _schedtwo_folder_files(folder)
    assert len(packages) == 1, packages
    package_name = next(iter(packages))
    assert packages[package_name] == b"full-package"
    assert source_record["revision"] == 1 and source_record["enabled"] is True, source_record
    assert source_record["last_success_name"] == package_name, (
        source_record, package_name)
    assert source_record["last_success_at"] is not None, source_record
    final = store.load()
    assert final.revision == 1 and final.enabled is True, final
    assert final.last_success_name == package_name, (final, package_name)
    assert final.last_success_at == source_record["last_success_at"], final
    assert store.config_path.read_bytes() == probe.snapshots[0]["src_bytes"]
    assert not list(store.store_dir.glob(".tmp-*.json"))
    assert outside.read_bytes() == b"keep-outside"
    assert "BACKUP_SCHEDULE_WRITE_FAILED" not in caplog.text, caplog.text

@pytest.mark.parametrize("winerror", [5, 32])
def test_schedule_atomic_publish_persistent_refusal_is_visible_and_keeps_old_success_and_packages(
    tmp_path, caplog, winerror
):
    import logging

    caplog.set_level(logging.WARNING)
    folder, folder_id, host, store, first, packages, _rid = (
        _schedtwo_setup_with_success(tmp_path)
    )
    foreign = folder / "unrelated-sentinel.bin"
    foreign.write_bytes(b"keep")
    before_packages = {**packages, foreign.name: b"keep"}
    old_raw = store.config_path.read_bytes()
    outside = tmp_path / "outside-sentinel.bin"
    outside.write_bytes(b"keep-outside")
    caplog.clear()
    with _SchedtwoReplaceProbe(store, winerror=winerror, fail_mode="always") as probe:
        _schedtwo_start_tick(host, _slot(1))
    assert probe.first_refusal.wait(5.0), (
        "success writer did not attempt schedule atomic publish")
    assert len(probe.snapshots) >= 1, probe.snapshots
    _schedtwo_assert_refused_publication(probe, old_raw)
    for snap in probe.snapshots:
        record = json.loads(snap["src_bytes"].decode("utf-8"))
        assert record["revision"] == 1 and record["last_success_name"] is not None
    assert store.config_path.read_bytes() == old_raw
    final = store.load()
    assert final.revision == 1 and final.enabled is True, final
    assert final.last_success_name == first.last_success_name, final
    assert final.last_success_at == first.last_success_at, final
    assert "BACKUP_SCHEDULE_WRITE_FAILED" in caplog.text, caplog.text
    after_packages = _schedtwo_folder_files(folder)
    for name, data in before_packages.items():
        assert after_packages.get(name) == data, (name, after_packages.get(name))
    new_names = sorted(set(after_packages) - set(before_packages))
    assert len(new_names) == 1, (before_packages, after_packages)
    assert after_packages[new_names[0]] == b"full-package"
    assert json.loads(probe.snapshots[0]["src_bytes"].decode("utf-8"))[
        "last_success_name"] == new_names[0]
    assert not list(store.store_dir.glob(".tmp-*.json"))
    assert outside.read_bytes() == b"keep-outside"
    assert all(
        Path(dest) != outside and folder not in Path(dest).parents
        for dest in probe.other_destinations
    ), probe.other_destinations

def test_schedule_atomic_publish_non_transient_failure_is_visible_and_preserves_state(
    tmp_path, caplog
):
    import logging

    caplog.set_level(logging.WARNING)
    folder, folder_id, host, store, first, packages, _rid = (
        _schedtwo_setup_with_success(tmp_path)
    )
    foreign = folder / "unrelated-sentinel.bin"
    foreign.write_bytes(b"keep")
    before_packages = {**packages, foreign.name: b"keep"}
    old_raw = store.config_path.read_bytes()
    outside = tmp_path / "outside-sentinel.bin"
    outside.write_bytes(b"keep-outside")
    caplog.clear()
    with _SchedtwoReplaceProbe(store, winerror=87, fail_mode="always") as probe:
        failure = None
        try:
            host.set_backup_schedule(
                _schedtwo_schedule_payload(folder_id, local_time="16:00")
            )
        except Exception as exc:  # noqa: BLE001 - expected surfaced failure
            failure = exc
    assert probe.first_refusal.is_set(), "atomic replace was never attempted"
    assert failure is not None, "non-transient failure was hidden"
    assert isinstance(failure, mh.MaintenanceHostError), type(failure)
    assert getattr(failure, "code", None) == "BACKUP_SCHEDULE_WRITE_FAILED", failure
    winerrors = []
    current = failure
    while current is not None:
        value = getattr(current, "winerror", None)
        if value is not None:
            winerrors.append(value)
        current = current.__cause__
    assert 87 in winerrors, (winerrors, repr(failure))
    _schedtwo_assert_refused_publication(probe, old_raw)
    assert not probe.other_destinations, probe.other_destinations
    assert store.config_path.read_bytes() == old_raw
    final = store.load()
    assert final.revision == first.revision, final
    assert final.local_time == first.local_time, final
    assert final.last_success_name == first.last_success_name, final
    assert final.last_success_at == first.last_success_at, final
    assert not list(store.store_dir.glob(".tmp-*.json"))
    assert _schedtwo_folder_files(folder) == before_packages
    assert outside.read_bytes() == b"keep-outside"
    assert "BACKUP_SCHEDULE_WRITE_FAILED" not in caplog.text, caplog.text