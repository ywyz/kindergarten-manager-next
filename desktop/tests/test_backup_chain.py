"""Pure synthetic tests for the backup version chain and the schedule record.

Only temporary directories and in-memory fakes are used: no real teacher
folder, credential, DPAPI blob or WebDAV server is touched.  The chain tests
pin the safety rules (safe names, parent links, broken/cyclic chains) and the
schedule tests pin the timing rules the teacher chose: disabled by default, a
first full point, one merged catch-up run, and a periodic re-base.
"""

from __future__ import annotations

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
    # At the due moment the run is due and it is an incremental point.
    assert schedule.plan_next(now=_slot(3)) == {
        "mode": "incremental",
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
    """Even a very old baseline keeps producing incremental points."""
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
        assert plan["mode"] == "incremental", (offset, plan)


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
    assert plan == {"mode": "incremental", "reason": "catch_up"}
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
        self.size = 1
        self.sha256 = "0" * 64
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
    def __init__(self, name: str, verified: bool = True):
        self.name = name
        self.verified = verified
        self.size = 1
        self.already_published = False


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

        return [Entry(name, size) for name, size in sizes.items()]

    def upload(self, package_path, snapshot_id, *, created_at=None, cancel=None, progress=None):
        data = Path(package_path).read_bytes()
        # Each publish needs its own immutable name, exactly like a real
        # server that never overwrites a final version.
        suffix = f"{100 + len(self.uploaded):032x}"
        name = bc.stamp_name(bc.NAME_PREFIX, suffix, now=STAMP)
        self.uploaded.append((name, data))
        self.uploads[name] = data
        return FakeUpload(name)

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
            sha256 = "0" * 64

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
    )
    return host, client


def test_webdav_incremental_uploads_the_delta_not_the_full_snapshot(tmp_path):
    """Regression: the uploaded artifact of an incremental request is the
    incremental container, never the intermediate full package."""
    service = IdentityService()
    incremental = FakeIncrementalContainer()
    uploads: dict[str, bytes] = {}
    host, client = build_webdav_host(
        tmp_path, service=service, incremental=incremental, uploads=uploads
    )
    # First point on an empty WebDAV series: full, and it is uploaded.
    host.start_webdav_backup(request_id="dav-full", password=None, explicit_plaintext=True)
    assert wait_phase(host, "dav-full", {"completed", "error"})["phase"] == "completed"
    assert len(client.uploaded) == 1
    first_name, first_bytes = client.uploaded[0]
    assert not first_bytes.startswith(b"DELTA")
    uploads[first_name] = first_bytes

    # Second request: an incremental point over the recorded head.
    host.start_webdav_backup(
        request_id="dav-inc",
        password=None,
        explicit_plaintext=True,
        backup_mode="incremental",
    )
    status = wait_phase(host, "dav-inc", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert incremental.calls, "no incremental container was created"
    assert len(client.uploaded) == 2
    inc_name, inc_bytes = client.uploaded[1]
    # The published bytes must be the incremental container.
    assert inc_bytes.startswith(b"DELTA"), inc_bytes[:32]

    # A third request must resolve the head by materialising it again.
    host.start_webdav_backup(
        request_id="dav-inc-2",
        password=None,
        explicit_plaintext=True,
        backup_mode="incremental",
    )
    third = wait_phase(host, "dav-inc-2", {"completed", "error"})
    assert third["phase"] == "completed", third
    assert len(client.uploaded) == 3
    assert client.uploaded[2][1].startswith(b"DELTA")
    assert len(incremental.calls) == 2


def test_webdav_second_layer_resolves_each_parent_back_to_full(tmp_path):
    """A head that is itself a delta is rebuilt through every layer first."""
    service = IdentityService()
    incremental = FakeIncrementalContainer()
    uploads: dict[str, bytes] = {}
    host, client = build_webdav_host(
        tmp_path, service=service, incremental=incremental, uploads=uploads
    )
    for index in range(3):
        host.start_webdav_backup(
            request_id=f"dav-layer-{index}",
            password=None,
            explicit_plaintext=True,
            backup_mode="full" if index == 0 else "incremental",
        )
        status = wait_phase(host, f"dav-layer-{index}", {"completed", "error"})
        assert status["phase"] == "completed", status
    # Two incremental layers were published over one full baseline.
    assert [data[:5] == b"DELTA" for _name, data in client.uploaded] == [
        False,
        True,
        True,
    ]
    # Building the third layer walked back through both earlier layers: the
    # two deltas plus the full baseline are downloaded again for the rebuild.
    assert len(client.downloaded) == 3


def test_webdav_recorded_head_missing_remotely_is_a_broken_chain(tmp_path):
    service = IdentityService()
    uploads: dict[str, bytes] = {}
    host, client = build_webdav_host(
        tmp_path,
        service=service,
        incremental=FakeIncrementalContainer(),
        uploads=uploads,
    )
    head = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(30), now=STAMP)
    bc.SeriesStore(tmp_path / "cred").record(
        f"webdav:{mh.MaintenanceHost._endpoint_fingerprint(host.webdav_store.load())}",
        name=head,
        kind="full",
        destination="webdav",
        at="2026-11-28T10:30:00Z",
    )
    # The recorded head no longer exists on the server: the worker must refuse
    # and publish nothing, instead of quietly starting another series.
    host.start_webdav_backup(
        request_id="dav-broken",
        password=None,
        explicit_plaintext=True,
        backup_mode="incremental",
    )
    status = wait_phase(host, "dav-broken", {"completed", "error"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "BACKUP_CHAIN_BROKEN"
    assert client.uploaded == []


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
    # The next day at the configured time is one incremental run.
    assert host._run_schedule_tick(now=_slot(1)) == {
        "mode": "incremental",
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
    assert catch_up == {"mode": "incremental", "reason": "catch_up"}
    deadline = clock.monotonic() + 5.0
    recorded = None
    while clock.monotonic() < deadline:
        recorded = bc.ScheduleStore(tmp_path / "cred").load().last_success_name
        if recorded:
            break
        clock.sleep(0.02)
    assert recorded
    assert host._run_schedule_tick(now=_slot(6)) is None


def test_a_scheduled_failure_is_not_retried_on_every_wake(tmp_path):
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
    # The first automatic point is full and succeeds.
    host._run_schedule_tick(now=_slot(0))
    deadline = clock.monotonic() + 5.0
    while clock.monotonic() < deadline:
        if bc.ScheduleStore(tmp_path / "cred").load().last_success_at:
            break
        clock.sleep(0.02)
    # Simulate the overdue incremental run refusing (container unavailable).
    # A refused start records the failure and returns no started plan.
    host.incremental_module = None
    assert host._run_schedule_tick(now=_slot(2)) is None
    recorded = bc.ScheduleStore(tmp_path / "cred").load()
    assert recorded.last_error == "BACKUP_INCREMENTAL_UNAVAILABLE"
    assert recorded.retry_after_at is not None
    # Every immediately following wake stays quiet (no retry storm).
    assert host._run_schedule_tick(now=_slot(2)) is None
    assert host._run_schedule_tick(now=_slot(2, 15)) is None


def test_a_manual_full_point_becomes_the_next_incremental_baseline(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    incremental = FakeIncrementalContainer()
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
    # An automatic (incremental) run later uses that manual full point.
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
    # The first automatic point is full by contract; then the next day's run
    # must be an incremental over the recorded head.
    host._run_schedule_tick(now=_slot(0))
    deadline = clock.monotonic() + 5.0
    while clock.monotonic() < deadline:
        if bc.ScheduleStore(tmp_path / "cred").load().last_success_at:
            break
        clock.sleep(0.02)
    plan = host._run_schedule_tick(now=_slot(3))
    assert plan is not None and plan["mode"] == "incremental"
    while clock.monotonic() < deadline + 5.0:
        if incremental.calls:
            break
        clock.sleep(0.02)
    assert incremental.calls
    # The first automatic point is its own full baseline (contract).  The
    # incremental worker records its own head after publishing, so wait for
    # that record before comparing (the phase goes terminal first).
    deadline2 = clock.monotonic() + 5.0
    head = None
    while clock.monotonic() < deadline2:
        head = bc.SeriesStore(tmp_path / "cred").load().get(host._series_key(folder))
        if head is not None and head["kind"] == "incremental":
            break
        clock.sleep(0.02)
    assert head is not None and head["kind"] == "incremental"
    assert incremental.calls[0]["parent_name"] != head["name"]
    # A manual point and an automatic point share one series key per folder,
    # which is what lets a later manual full point become the next baseline.
    assert bc.folder_digest(folder) in host._series_key(folder)


def test_a_chinese_named_manual_full_point_becomes_the_next_baseline(tmp_path):
    """Regression: a teacher's renamed full point must not be ignored.

    The manual save dialog offers ``kindergarten-backup.kgmbackup``; a teacher
    may rename that point to something like 「手动完整快照.kgmbackup」.  That
    file is a legal local baseline, so the next automatic incremental must use
    it as the parent rather than falling back to an older generated file.
    """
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

    # An incremental point over that head uses the Chinese name as parent.
    inc_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(40), now=STAMP)
    inc_id = host.register_target(folder / inc_name, inc_name)["target_id"]
    host.start_backup(
        request_id="manual-cn-inc",
        target_id=inc_id,
        password=None,
        explicit_plaintext=True,
        backup_mode="incremental",
    )
    status = wait_phase(host, "manual-cn-inc", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert incremental.calls and incremental.calls[0]["parent_name"] == manual_name


def test_second_local_incremental_materialises_the_whole_chain(tmp_path):
    """Regression: writing a second local layer must not pass a delta as the
    full parent (that produced BACKUP_MAGIC_INVALID in production)."""
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    incremental = FakeIncremental()
    host = build_host(tmp_path, service=service, incremental=incremental)
    first_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(41), now=STAMP)
    first_id = host.register_target(folder / first_name, first_name)["target_id"]
    host.start_backup(
        request_id="chain-full",
        target_id=first_id,
        password=None,
        explicit_plaintext=True,
        backup_mode="full",
    )
    assert wait_phase(host, "chain-full", {"completed"})["phase"] == "completed"
    for index, seed in enumerate((42, 43), start=1):
        name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(seed), now=STAMP)
        target_id = host.register_target(folder / name, name)["target_id"]
        host.start_backup(
            request_id=f"chain-inc-{index}",
            target_id=target_id,
            password=None,
            explicit_plaintext=True,
            backup_mode="incremental",
        )
        status = wait_phase(host, f"chain-inc-{index}", {"completed", "error"})
        assert status["phase"] == "completed", (index, status)
    # Both layers were written, and the second one read the *rebuilt* full
    # package (not the raw delta) while recording the delta's name as parent.
    assert len(incremental.calls) == 2
    assert incremental.calls[1]["parent_name"] == bc.stamp_name(
        bc.NAME_PREFIX, snapshot_id(42), now=STAMP
    )
    assert incremental.calls[1]["parent"] == "rebuilt-1.kgmbackup"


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


def test_last_recoverable_layer_publishes_then_the_next_is_refused(tmp_path):
    """Creating allows one fewer position than restoring.

    With a small injected budget, a chain at ``limit - 1`` layers may publish
    one more (restorable), and the following attempt is refused before
    anything is written, leaving the head and folder untouched.
    """
    folder = tmp_path / "target"
    folder.mkdir()
    service = IdentityService()
    host = build_host(tmp_path, service=service, incremental=None)
    host.incremental_module = SyntheticChain()
    limit = 4
    monkeypatched = pytest.MonkeyPatch()
    monkeypatched.setattr(mh, "MAX_CHAIN_LAYERS", limit)
    try:
        root_name = "kgm-backup-20261001T000000Z-" + "a" * 32 + ".kgmbackup"
        (folder / root_name).write_text("identity-root", encoding="utf-8")
        previous = root_name
        for index in range(limit - 1):
            name = "kgm-backup-202610%02dT000000Z-%032x.kgmbackup" % (
                index + 2,
                300 + index,
            )
            _write_delta(folder / name, previous)
            previous = name
        bc.SeriesStore(tmp_path / "cred").record(
            host._series_key(folder),
            name=previous,
            kind="incremental",
            destination="local",
            at="2026-11-28T10:30:00Z",
        )
        # The last recoverable layer publishes successfully.
        last_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(91), now=STAMP)
        last_id = host.register_target(folder / last_name, last_name)["target_id"]
        host.start_backup(
            request_id="last-ok",
            target_id=last_id,
            password=None,
            explicit_plaintext=True,
            backup_mode="incremental",
        )
        status = wait_phase(host, "last-ok", {"completed", "error"})
        assert status["phase"] == "completed", status
        published_head = bc.SeriesStore(tmp_path / "cred").load()[
            host._series_key(folder)
        ]
        assert published_head["name"] == last_name

        # One more is refused, and neither the folder nor the head changes.
        before = sorted(p.name for p in folder.iterdir())
        next_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(92), now=STAMP)
        next_id = host.register_target(folder / next_name, next_name)["target_id"]
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_backup(
                request_id="one-too-many",
                target_id=next_id,
                password=None,
                explicit_plaintext=True,
                backup_mode="incremental",
            )
        assert caught.value.code == "BACKUP_CHAIN_TOO_LONG"
        assert "完整备份" in caught.value.message
        assert sorted(p.name for p in folder.iterdir()) == before
        assert not (folder / next_name).exists()
        assert (
            bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
            == published_head
        )
    finally:
        monkeypatched.undo()


def test_more_than_thirty_layers_may_keep_growing(tmp_path):
    """The everyday "daily incremental" use never hits a 30-day wall."""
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
    assert host._incremental_parent("incremental", folder, None) is not None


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


def test_incremental_on_an_empty_series_creates_the_first_full_point(tmp_path):
    """Regression: an *empty* series satisfies an incremental request with the
    contract's first full point, and the result reports the actual mode."""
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
    # A full baseline was actually written and no incremental call was made.
    assert service.calls and len(service.calls) == 1
    assert incremental.calls == []
    assert target.read_bytes() == b"full-package"
    notice = status["protection"]["display_text"]
    assert "备份文件" in notice
    head = bc.SeriesStore(tmp_path / "cred").load()[host._series_key(folder)]
    assert head["kind"] == "full"


def test_full_backup_then_incremental_uses_the_recorded_head(tmp_path):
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
    # The parent full package is staged (copied) before being read, so the
    # recorded parent *name* is what matters; the staged copy keeps the bytes.
    assert incremental.calls == [
        {"parent_name": full_name, "parent": "layer-0.kgmbackup", "password": "pw"}
    ]
    assert inc_target.read_bytes().startswith(b"DELTA")
    # The recorded head is the incremental package.
    head = bc.SeriesStore(tmp_path / "cred").load()[
        host._series_key(folder)
    ]
    assert head["name"] == inc_name
    assert head["kind"] == "incremental"


def test_a_removed_head_file_is_a_broken_chain(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, incremental=FakeIncremental())
    full_name = bc.stamp_name(bc.NAME_PREFIX, snapshot_id(13), now=STAMP)
    # Record a head whose file does not exist on disk.
    bc.SeriesStore(tmp_path / "cred").record(
        host._series_key(folder),
        name=full_name,
        kind="full",
        destination="local",
        at="2026-11-28T10:30:00Z",
    )
    target = folder / bc.stamp_name(bc.NAME_PREFIX, snapshot_id(14), now=STAMP)
    target_id = host.register_target(target, target.name)["target_id"]
    with pytest.raises(mh.MaintenanceHostError) as caught:
        host.start_backup(
            request_id="inc-broken",
            target_id=target_id,
            password="pw",
            explicit_plaintext=False,
            backup_mode="incremental",
        )
    assert caught.value.code == "BACKUP_CHAIN_BROKEN"


def test_incremental_without_the_module_is_unavailable(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    host = build_host(tmp_path, incremental=None)
    target = folder / bc.stamp_name(bc.NAME_PREFIX, snapshot_id(15), now=STAMP)
    target_id = host.register_target(target, target.name)["target_id"]
    with pytest.raises(mh.MaintenanceHostError) as caught:
        host.start_backup(
            request_id="inc-module",
            target_id=target_id,
            password="pw",
            explicit_plaintext=False,
            backup_mode="incremental",
        )
    assert caught.value.code == "BACKUP_INCREMENTAL_UNAVAILABLE"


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
    host.webdav_store = object()  # endpoint presence only; no request is made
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
    assert host._run_schedule_tick(now=later)["mode"] == "incremental"
    assert calls[-1]["include_ai_config"] is True
    assert calls[-1]["backup_mode"] == "incremental"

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
    assert host.get_backup_schedule()["schedule"]["include_ai_config"] is True

    # Rotating the backup password keeps the opt-in but starts a fresh full
    # point, so no incremental can pair a new key with an old-password parent.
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
    rotated = store.load()
    assert rotated.include_ai_config is True
    plan = host._run_schedule_tick(now=later + timedelta(hours=13))
    assert plan == {"mode": "full", "reason": "policy_rebase"}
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
