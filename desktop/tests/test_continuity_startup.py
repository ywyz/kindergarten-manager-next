"""WD2 startup/reconnect read-only check and pre-publish gate tests.

All tests use synthetic archives, credentials, loopback TLS servers and
explicitly injected relation verdicts.  The default production decider is
never changed: unknown relationships and empty directories remain blocked.
No production service, real credential or DPAPI store is used.
"""

from __future__ import annotations

import hashlib
import json
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest

import backup_chain
import continuity_store as cs
import maintenance_host as mh
import webdav_backup as wb
import webdav_credentials as wc
import test_webdav_backup as webdav_support
import test_wd1_baseline as wd1_baseline
import wd1_fixtures as fx
from app.local import backup_snapshot
from app.local.runtime import LocalRuntime
from tests.local.wd1_fixtures import (
    WD0_FIXED_IDS,
    WD0_LAST_SUCCESS,
    WD0_SCHEDULE_NOW,
    WD0_T0,
    WD0_T1,
    WD0_T2,
)
from webdav_credentials import WebdavEndpoint

_FORBIDDEN_BEFORE_LIST_RELEASE = {"MKCOL", "PUT", "MOVE", "DELETE", "GET", "HEAD"}


def _safe_relation(_context):
    return {"verdict": "safe_same_source", "reason": "test-explicit-verdict"}


def _utc_now():
    return datetime.now(timezone.utc)


def _wait_until(predicate, *, timeout=5.0, label="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.005)
    raise AssertionError(f"{label} not reached: {last!r}")


def _wait_phase(host, request_id, phases, timeout=10.0):
    def probe():
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            status = result["status"]
            if status["phase"] in phases:
                return status
        return None

    return _wait_until(probe, timeout=timeout, label=f"phase {phases} {request_id}")


def _wait_check(host, predicate, *, timeout=5.0, label="check"):
    def probe():
        status = host.webdav_check_status()
        return status if predicate(status) else None

    return _wait_until(probe, timeout=timeout, label=label)


def _wait_check_thread_exit(check_id: str, *, timeout=5.0):
    prefix = f"maintenance-webdav-check-{check_id[:8]}"
    _wait_until(
        lambda: not any(
            thread.name == prefix and thread.is_alive()
            for thread in threading.enumerate()
        ),
        timeout=timeout,
        label=f"thread exit {prefix}",
    )


class _EndpointStore:
    def __init__(self, endpoint, *, configured=True, generation="c1"):
        self.loaded = endpoint
        self.configured = bool(configured)
        self._generation = generation
        self.saved: dict | None = None

    def config_generation(self):
        return self._generation if self.configured else ""

    def load(self):
        if not self.configured:
            raise wc.WebdavCredentialError("WEBDAV_NOT_CONFIGURED", "尚未配置 WebDAV")
        return self.loaded

    def status(self):
        if not self.configured:
            return {"configured": False}
        return {
            "configured": True,
            "url": self.loaded.url,
            "username": self.loaded.username,
            "password_available": True,
        }

    def save(self, *, url, username, password, config_generation=None):
        self.loaded = WebdavEndpoint(
            url=url, username=username, password=password
        )
        self.configured = True
        self._generation = config_generation or (self._generation + "x")
        self.saved = {
            "url": url,
            "username": username,
            "password": password,
        }
        return self.status()


def _stream_sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


class _FakeBackup:
    def __init__(self, *, payload=b"synthetic-wd2-payload"):
        self.payload = payload
        self.calls = 0
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()
        self.error: BaseException | None = None
        self.snapshot_ids: list[str] = []

    def create(self, target, *, password, cancel, progress):
        self.calls += 1
        self.entered.set()
        self.gate.wait(5.0)
        if self.error is not None:
            raise self.error
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        webdav_support.build_plaintext_package(path, payload=self.payload)
        snapshot_id = f"{self.calls:032x}"
        self.snapshot_ids.append(snapshot_id)
        sha256, size = _stream_sha256(path)
        if progress is not None:
            progress(
                {"stage": "verify", "done": 1, "total": 1, "message": "校验完成"}
            )
        return SimpleNamespace(
            path=path,
            snapshot_id=snapshot_id,
            size=size,
            sha256=sha256,
            verified=True,
            manifest={"created_at": "2026-11-19T12:00:00+00:00"},
        )


class _FakeClient:
    def __init__(self, *, versions=None):
        self.list_calls = 0
        self.list_errors: list[BaseException | None] = []
        self.list_hook = None
        self.list_events: list[threading.Event] = []
        self.versions = list(versions or [])
        self.ensure_calls = 0
        self.uploads: list[dict] = []
        self.upload_gate: threading.Event | None = None
        self.lock = threading.Lock()

    def list_versions(self):
        with self.lock:
            self.list_calls += 1
            call_no = self.list_calls
        if self.list_hook is not None:
            hook = self.list_hook
            if call_no <= len(self.list_events):
                self.list_events[call_no - 1].set()
            return hook(call_no, self)
        if call_no <= len(self.list_events):
            self.list_events[call_no - 1].set()
        if self.list_errors:
            error = self.list_errors.pop(0)
            if error is not None:
                raise error
        return list(self.versions)

    def ensure_collection(self, timeout=None):
        self.ensure_calls += 1
        return {"ok": True, "created": False}

    def upload(
        self,
        package_path,
        snapshot_id,
        *,
        created_at=None,
        cancel=None,
        progress=None,
    ):
        if self.upload_gate is not None:
            assert self.upload_gate.wait(10.0)
        name = wb.remote_name_for(
            snapshot_id, now=wb._coerce_utc(created_at)
        )
        sha256, size = _stream_sha256(Path(package_path))
        self.uploads.append(
            {
                "name": name,
                "snapshot_id": snapshot_id,
                "size": size,
                "sha256": sha256,
            }
        )
        version = wb.WebdavVersion(
            name=name, size=size, modified_at=None
        )
        self.versions.append(version)
        if progress is not None:
            progress(
                {"stage": "upload", "done": size, "total": size}
            )
        return SimpleNamespace(
            name=name,
            size=size,
            already_published=False,
            verified=True,
            proof_kind="sha256",
            remote_sha256=sha256,
            remote_size=size,
            proof_name=name,
        )


class _FakeLedger:
    def __init__(self, *, restore=None):
        self.state = {
            "device_id": "d" * 32,
            "profile_id": "f" * 32,
            "generation": "g" * 32,
            "observed_n": None,
            "restore": restore,
            "config_transitions": {},
            "scopes": {},
        }
        self.unavailable = False

    def load(self):
        return dict(self.state)

    def sync_archive(self, profile_id=None, *, observed_n=None):
        if self.state.get("restore") is None:
            if profile_id is not None and self.state.get("profile_id") != profile_id:
                self.state["profile_id"] = profile_id
                # Deterministic stand-in for ContinuityStore's new random
                # generation token on archive lineage rotation.
                self.state["generation"] = "h" * 32
            if observed_n is not None:
                self.state["observed_n"] = observed_n
        return dict(self.state)


def _webdav_schedule(
    tmp_path,
    *,
    last_success_at=None,
    revision=17,
    interval_hours=1,
):
    store = backup_chain.ScheduleStore(tmp_path / "schedule-cred")
    schedule = backup_chain.BackupSchedule(
        enabled=True,
        destination="webdav",
        revision=revision,
        encrypted=False,
        interval_hours=interval_hours,
        policy_generation="policy-17",
    )
    if last_success_at is not None:
        schedule.record_success(
            name="kgm-backup-20261119T120000Z-" + "a" * 32 + ".kgmbackup",
            destination="webdav",
            full=True,
            now=last_success_at,
        )
    store.save(schedule)
    return store


def _fake_host(
    tmp_path,
    *,
    client=None,
    store=None,
    backup=None,
    decider=None,
    schedule_store=None,
    continuity_store=None,
    check_retry_delays=(5.0, 30.0, 120.0),
    check_timeout=30.0,
):
    client = client or _FakeClient()
    backup = backup or _FakeBackup()
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    store = store or _EndpointStore(endpoint)
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        schedule_store=schedule_store,
        continuity_store=continuity_store,
        webdav_relation_decider=decider,
        check_retry_delays=check_retry_delays,
        check_timeout=check_timeout,
    )
    return host, backup, client, store


def _instrument_state(state):
    original_record = state.record

    def record_with_depth(method, path, headers):
        original_record(method, path, headers)
        with state.lock:
            entry = state.requests[-1]
            entry["depth"] = (
                headers.get("Depth") if headers is not None else None
            )
            entry["seq"] = len(state.requests)

    state.record = record_with_depth


def _arm_depth1_gate(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    box = {"armed": True}
    original_send = webdav_support.WebdavHandler.send_response

    def gated_send(handler, code, *args, **kwargs):
        if (
            box["armed"]
            and getattr(handler, "command", None) == "PROPFIND"
            and (handler.headers.get("Depth") or "").strip() == "1"
        ):
            box["armed"] = False
            started.set()
            assert release.wait(10.0)
        return original_send(handler, code, *args, **kwargs)

    monkeypatch.setattr(
        webdav_support.WebdavHandler, "send_response", gated_send
    )
    return box, started, release


def _real_host(
    tmp_path,
    endpoint,
    state,
    cert,
    port,
    *,
    backup=None,
    decider=None,
    schedule_store=None,
    check_retry_delays=(5.0, 30.0, 120.0),
    check_timeout=30.0,
):
    backup = backup or _FakeBackup()
    store = _EndpointStore(endpoint)

    def factory(actual):
        context = ssl.create_default_context(cafile=str(cert))
        return wb.WebdavClient(
            actual,
            ssl_context=context,
            connect_timeout=5.0,
            io_timeout=5.0,
            operation_timeout=30.0,
            rate_bytes_per_second=0,
        )

    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=factory,
        webdav_work_root=tmp_path / "webdav-work",
        schedule_store=schedule_store,
        webdav_relation_decider=decider,
        check_retry_delays=check_retry_delays,
        check_timeout=check_timeout,
    )
    return host, backup, store


def _methods(state, start=0):
    with state.lock:
        return [item["method"] for item in state.requests[start:]]


def test_wd2_startup_zero_write_before_held_depth1_list_release(
    tmp_path, monkeypatch
):
    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    root_a.mkdir()
    root_b.mkdir()
    runtime_a = fx.initialize_runtime(
        root_a,
        request_id="33333333-3333-4333-8333-333333333333",
        display_name="WD0 教师 A",
    )
    runtime_b = fx.initialize_runtime(
        root_b,
        request_id="44444444-4444-4444-8444-444444444444",
        display_name="WD0 教师 B",
    )
    host = None
    lister = None
    list_started = threading.Event()
    list_release = threading.Event()
    try:
        fx.set_auto_save_preference(runtime_a, 5)
        p0 = fx.create_fixed_snapshot(
            runtime_a,
            tmp_path / "P0.kgmbackup",
            when=WD0_T0,
            snapshot_hex=WD0_FIXED_IDS[0],
        )
        fx.set_auto_save_preference(runtime_b, 10)
        p1 = fx.create_fixed_snapshot(
            runtime_b,
            tmp_path / "P1.kgmbackup",
            when=WD0_T1,
            snapshot_hex=WD0_FIXED_IDS[1],
        )
        fx.set_auto_save_preference(runtime_a, 15)
        run_root = tmp_path / "dav-run"
        run_root.mkdir()
        with webdav_support.running_server(run_root) as (state, cert, port):
            _instrument_state(state)
            endpoint = WebdavEndpoint(
                url=f"https://127.0.0.1:{port}/dav/",
                username=state.username,
                password=state.password,
            )
            client = webdav_support.make_client(state, cert, port)
            up0 = client.upload(
                p0.path,
                p0.snapshot_id,
                created_at=p0.manifest["created_at"],
            )
            up1 = client.upload(
                p1.path,
                p1.snapshot_id,
                created_at=p1.manifest["created_at"],
            )
            assert (state.root / "dav" / up0.name).is_file()
            assert (state.root / "dav" / up1.name).is_file()
            credential_root = root_a / "host-cred"
            schedule = backup_chain.BackupSchedule(
                enabled=True,
                destination="webdav",
                revision=17,
                encrypted=False,
                interval_hours=1,
            )
            schedule.record_success(
                name=up0.name,
                destination="webdav",
                full=True,
                now=datetime.fromisoformat(WD0_LAST_SUCCESS),
            )
            host = wd1_baseline._wd0_host(
                runtime_a,
                endpoint,
                state,
                cert,
                port,
                credential_root=credential_root,
            )
            host.schedule_store.save(schedule)

            gate = {"armed": True}
            original_send = webdav_support.WebdavHandler.send_response

            def gated_send(handler, code, *args, **kwargs):
                if (
                    gate["armed"]
                    and getattr(handler, "command", None) == "PROPFIND"
                    and (handler.headers.get("Depth") or "").strip() == "1"
                ):
                    gate["armed"] = False
                    list_started.set()
                    assert list_release.wait(10.0)
                return original_send(handler, code, *args, **kwargs)

            monkeypatch.setattr(
                webdav_support.WebdavHandler, "send_response", gated_send
            )
            list_result = {}
            list_errors = []

            def read_list():
                try:
                    list_result["listing"] = host.webdav_list_versions()
                except BaseException as exc:  # noqa: BLE001
                    list_errors.append(repr(exc))

            lister = threading.Thread(target=read_list, daemon=True)
            lister.start()
            assert list_started.wait(10.0)
            with state.lock:
                held_index = len(state.requests)
                held_request = dict(state.requests[-1])
            assert held_request["method"] == "PROPFIND"
            assert (held_request.get("depth") or "").strip() == "1"
            assert not list_release.is_set()

            plan = host._run_schedule_tick(
                now=datetime.fromisoformat(WD0_SCHEDULE_NOW)
            )
            with state.lock:
                during = [dict(entry) for entry in state.requests[held_index:]]
            list_held_during_observation = not list_release.is_set()
            list_release.set()
            lister.join(timeout=10.0)

            writes_before_release = [
                entry
                for entry in during
                if entry["method"] in _FORBIDDEN_BEFORE_LIST_RELEASE
            ]
            evidence = {
                "test": (
                    "test_wd2_startup_zero_write_before_held_depth1_list_release"
                ),
                "list_held_during_observation": list_held_during_observation,
                "held_request_method": held_request["method"],
                "held_request_depth": held_request.get("depth"),
                "plan": plan,
                "requests_while_held": [
                    {
                        "seq": entry.get("seq"),
                        "method": entry["method"],
                        "depth": entry.get("depth"),
                    }
                    for entry in during
                ],
                "writes_before_release": [
                    {"seq": entry.get("seq"), "method": entry["method"]}
                    for entry in writes_before_release
                ],
                "list_errors": list_errors,
                "list_completed": bool(list_result.get("listing")),
            }
            print(
                "WD2_G2_BATCH01_EVIDENCE "
                + json.dumps(evidence, ensure_ascii=False, sort_keys=True)
            )
            assert list_held_during_observation is True
            assert writes_before_release == [], (
                "WD2_ZERO_WRITE_RED: forbidden request(s) completed before "
                "the held Depth 1 list was answered: "
                + json.dumps(writes_before_release, ensure_ascii=False)
            )
            assert plan is None
            assert list_errors == []
            assert [
                item["name"] for item in list_result["listing"]["versions"]
            ] == [up1.name, up0.name]
            status = host.webdav_check_status()
            assert status["state"] == "blocked"
            assert status["classification"] == "needs_wd3"
            assert status["error_code"] is None
            host.retire()
            host = None
    finally:
        list_release.set()
        if lister is not None:
            lister.join(timeout=10.0)
        if host is not None:
            host.retire()
        runtime_a.dispose()
        runtime_b.dispose()


def test_startup_check_starts_readonly_and_blocks_due_tick_while_held(
    tmp_path, monkeypatch
):
    (tmp_path / "server").mkdir()
    with webdav_support.running_server(tmp_path / "server") as (
        state,
        cert,
        port,
    ):
        _instrument_state(state)
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password,
        )
        schedule_store = _webdav_schedule(
            tmp_path,
            last_success_at=_utc_now() - timedelta(hours=5),
        )
        host, backup, _store = _real_host(
            tmp_path,
            endpoint,
            state,
            cert,
            port,
            schedule_store=schedule_store,
        )
        _box, list_started, list_release = _arm_depth1_gate(monkeypatch)
        try:
            # Startup check call returns immediately; it does not block the
            # window/main thread while the network response is pending.
            startup_result = host.start_startup_check()
            assert startup_result is not None
            assert startup_result["state"] in {"checking", "pending"}
            assert list_started.wait(10.0)
            assert not list_release.is_set()
            with state.lock:
                held = [dict(item) for item in state.requests]
            assert [item["method"] for item in held] == ["PROPFIND"]
            assert (held[0].get("depth") or "").strip() == "1"
            assert backup.calls == 0
            status = host.webdav_check_status()
            assert status["state"] == "checking"

            # The scheduler tick is deferred and zero-write while the list is
            # held; the persisted due anchor/success time is untouched.
            plan = host._run_schedule_tick(now=_utc_now())
            assert plan is None
            assert backup.calls == 0
            assert [item["method"] for item in state.requests] == ["PROPFIND"]
            record = schedule_store.load()
            assert record.failure_count == 0
            assert record.last_error is None

            # A manual backup attempt also cannot bypass the pending check.
            with pytest.raises(mh.MaintenanceHostError) as pending:
                host.start_webdav_backup(
                    request_id="manual-while-check-held",
                    password=None,
                    explicit_plaintext=True,
                )
            assert pending.value.code == "WEBDAV_CHECK_PENDING"
            assert backup.calls == 0
            assert [item["method"] for item in state.requests] == ["PROPFIND"]

            list_release.set()
            final = _wait_check(
                host,
                lambda value: value["state"] not in {"checking", "retry_wait"},
                label="startup check final",
            )
            assert final["state"] == "blocked"
            assert final["classification"] == "needs_wd3"
            assert final["complete"] is True
            assert final["empty"] is True
            assert final["raw_valid_count"] == 0
            assert final["reason"] == "EMPTY_TARGET_UNCONFIRMED"
            assert (
                host._run_schedule_tick(now=_utc_now()) is None
            )
            assert backup.calls == 0
            assert [item["method"] for item in state.requests] == ["PROPFIND"]
        finally:
            list_release.set()
            host.retire()


def test_local_backup_continues_while_webdav_check_is_held(
    tmp_path, monkeypatch
):
    (tmp_path / "server").mkdir()
    with webdav_support.running_server(tmp_path / "server") as (
        state,
        cert,
        port,
    ):
        _instrument_state(state)
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password,
        )
        host, backup, _store = _real_host(
            tmp_path, endpoint, state, cert, port
        )
        _box, list_started, list_release = _arm_depth1_gate(monkeypatch)
        try:
            host.start_startup_check()
            assert list_started.wait(10.0)
            local_path = tmp_path / "local-while-held.kgmbackup"
            target = host.register_target(local_path, local_path.name)
            ref = host.start_backup(
                request_id="local-while-check-held",
                target_id=target["target_id"],
                password=None,
                explicit_plaintext=True,
            )
            status = _wait_phase(
                host, ref["request_id"], {"completed", "error"}
            )
            assert status["phase"] == "completed", status
            assert local_path.is_file()
            assert backup.calls == 1
            assert [item["method"] for item in state.requests] == [
                "PROPFIND"
            ]
            assert backup.snapshot_ids
        finally:
            list_release.set()
            host.retire()


def test_unconfigured_no_webdav_makes_zero_requests(tmp_path):
    class UnconfiguredStore(_EndpointStore):
        def load(self):
            raise wc.WebdavCredentialError(
                "WEBDAV_NOT_CONFIGURED", "尚未配置 WebDAV"
            )

    client = _FakeClient()
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        webdav_store=UnconfiguredStore(
            WebdavEndpoint(
                url="https://dav.example/backup/",
                username="teacher",
                password="secret",
            ),
            configured=False,
        ),
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
    )
    try:
        assert host.start_startup_check() is None
        assert host.webdav_check_status()["state"] == "not_started"
        assert client.list_calls == 0
        assert client.ensure_calls == 0
        assert client.uploads == []
        assert backup.calls == 0
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.webdav_list_versions()
        assert caught.value.code == "WEBDAV_NOT_CONFIGURED"
        assert client.list_calls == 0
    finally:
        host.retire()

    # A host without a WebDAV store also has no check/network activity.
    host2 = mh.MaintenanceHost(backup_service=_FakeBackup())
    try:
        assert host2.start_startup_check() is None
        assert host2.webdav_check_status()["state"] == "not_started"
    finally:
        host2.retire()


def test_reconnect_retry_depth1_hold_zero_write_then_safe_publish_once(
    tmp_path, monkeypatch
):
    (tmp_path / "server").mkdir()
    with webdav_support.running_server(tmp_path / "server") as (
        state,
        cert,
        port,
    ):
        _instrument_state(state)
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password,
        )
        schedule_store = _webdav_schedule(tmp_path)
        host, backup, _store = _real_host(
            tmp_path,
            endpoint,
            state,
            cert,
            port,
            backup=_FakeBackup(payload=b"reconnect-safe"),
            decider=_safe_relation,
            schedule_store=schedule_store,
            check_retry_delays=(0.05, 0.05, 0.05),
        )
        _box, list_started, list_release = _arm_depth1_gate(monkeypatch)
        original_propfind = webdav_support.WebdavHandler.do_PROPFIND
        offline = {"failed": False}

        def offline_first(handler):
            if not offline["failed"]:
                offline["failed"] = True
                handler.state.record(
                    "PROPFIND", handler.path, handler.headers
                )
                handler._abort()
                return
            return original_propfind(handler)

        monkeypatch.setattr(
            webdav_support.WebdavHandler, "do_PROPFIND", offline_first
        )
        try:
            assert host.start_startup_check() is not None
            assert list_started.wait(10.0)
            with state.lock:
                raw = [dict(item) for item in state.requests]
            assert [item["method"] for item in raw] == [
                "PROPFIND",
                "PROPFIND",
            ]
            assert (raw[1].get("depth") or "").strip() == "1"
            status = _wait_check(
                host,
                lambda value: value["attempts"] >= 2,
                label="retry attempt 2",
            )
            assert status["state"] == "checking"
            assert backup.calls == 0

            # Offline retry is again held at Depth 1: due tick stays zero-write.
            assert host._run_schedule_tick(now=_utc_now()) is None
            assert backup.calls == 0
            assert [item["method"] for item in state.requests] == [
                "PROPFIND",
                "PROPFIND",
            ]
            assert all(
                item["method"] == "PROPFIND" for item in state.requests
            )
            assert not any(
                item["method"] == "GET" for item in state.requests
            )
            list_release.set()
            final = _wait_check(
                host,
                lambda value: value["state"] == "complete",
                label="reconnect safe check",
            )
            assert final["classification"] == "safe_same_source"
            assert final["attempts"] == 2
            assert final["complete"] is True
            record_before = schedule_store.load()
            assert record_before.last_success_at is None
            assert record_before.failure_count == 0

            plan = host._run_schedule_tick(now=_utc_now())
            assert plan == {"mode": "full", "reason": "first"}
            op = _wait_phase(
                host,
                [
                    item["request_id"]
                    for item in host._ops.values()
                    if item.get("_scheduled")
                ][0],
                {"completed", "error"},
            )
            assert op["phase"] == "completed", op
            assert len(backup.snapshot_ids) == 1
            record_after = schedule_store.load()
            assert record_after.last_success_name is not None
            assert record_after.last_success_name.endswith(".kgmbackup")
            assert record_after.failure_count == 0
            # Pre-publish re-list + existing upload path: no MKCOL/DELETE.
            methods = _methods(state)
            assert methods.count("PUT") == 1
            assert methods.count("MOVE") == 1
            assert "MKCOL" not in methods
            assert "DELETE" not in methods
            with state.lock:
                requests = [dict(item) for item in state.requests]
            partial_puts = [
                item for item in requests
                if item["method"] == "PUT" and ".partial" in item["path"]
            ]
            assert len(partial_puts) == 1
            move_index = next(
                index
                for index, item in enumerate(requests)
                if item["method"] == "MOVE"
            )
            final_name = record_after.last_success_name
            assert final_name.endswith(".kgmbackup")
            # The real final GET SHA-256 readback must happen after MOVE on
            # the final object, not merely as the preflight GET before PUT.
            assert any(
                item["method"] == "GET"
                and item["path"].endswith(final_name)
                for item in requests[move_index + 1 :]
            )
            assert any(
                item["method"] == "GET"
                and item["path"].endswith(final_name)
                for item in requests[: requests.index(partial_puts[0])]
            )
            # Second tick at the same moment does not duplicate the catch-up.
            assert host._run_schedule_tick(now=_utc_now()) is None
            assert len(backup.snapshot_ids) == 1
        finally:
            list_release.set()
            host.retire()


def test_check_failures_bounded_backoff_and_preserved_schedule(tmp_path):
    now = _utc_now()
    old_success = now - timedelta(hours=3)
    # Non-retryable auth failure: one attempt, no schedule failure/backoff.
    for code, classification, expected_attempts in (
        ("WEBDAV_AUTH_FAILED", "auth_failed", 1),
        ("WEBDAV_COLLECTION_FAILED", "collection_missing", 1),
        ("WEBDAV_RESPONSE_INVALID", "response_invalid", 1),
    ):
        client = _FakeClient()
        client.list_errors = [wb.WebdavError(code, "synthetic failure")]
        schedule_store = _webdav_schedule(
            tmp_path / code, last_success_at=old_success
        )
        before = schedule_store.load().as_record()
        host, backup, _c, _s = _fake_host(
            tmp_path / code,
            client=client,
            decider=_safe_relation,
            schedule_store=schedule_store,
            check_retry_delays=(0.01, 0.02, 0.03),
        )
        try:
            host.start_startup_check()
            status = _wait_check(
                host,
                lambda value: value["state"] == "error",
                label=code,
            )
            assert status["attempts"] == expected_attempts
            assert status["classification"] == classification
            assert client.list_calls == 1
            assert host._run_schedule_tick(now=now) is None
            assert client.list_calls == 1
            assert client.ensure_calls == 0
            assert client.uploads == []
            assert backup.calls == 0
            assert schedule_store.load().as_record() == before
            with pytest.raises(mh.MaintenanceHostError) as blocked:
                host.start_webdav_backup(
                    request_id=f"manual-{code}",
                    password=None,
                    explicit_plaintext=True,
                )
            assert blocked.value.code == "WEBDAV_CHECK_BLOCKED"
            assert client.uploads == []
            assert backup.calls == 0
        finally:
            host.retire()

    # Retryable failure is bounded to 1 + 3 attempts, then remains blocked.
    client = _FakeClient()
    client.list_errors = [
        wb.WebdavError("WEBDAV_TIMEOUT", "synthetic timeout")
        for _ in range(10)
    ]
    schedule_store = _webdav_schedule(
        tmp_path / "timeout", last_success_at=old_success
    )
    before = schedule_store.load().as_record()
    host, backup, _c, _s = _fake_host(
        tmp_path / "timeout",
        client=client,
        decider=_safe_relation,
        schedule_store=schedule_store,
        check_retry_delays=(0.01, 0.02, 0.03),
    )
    try:
        host.start_startup_check()
        status = _wait_check(
            host, lambda value: value["state"] == "error", label="timeout"
        )
        assert status["attempts"] == 4
        assert status["classification"] == "retry_exhausted"
        assert status["code"] == "WEBDAV_TIMEOUT"
        assert client.list_calls == 4
        assert host._run_schedule_tick(now=now) is None
        assert client.list_calls == 4
        assert client.ensure_calls == 0
        assert client.uploads == []
        assert backup.calls == 0
        assert schedule_store.load().as_record() == before
    finally:
        host.retire()

    # Success after two transient failures resets retry state and unlocks only
    # when the explicit relation verdict is safe.
    client = _FakeClient()
    client.list_errors = [
        wb.WebdavError("WEBDAV_CONNECT_FAILED", "synthetic offline"),
        wb.WebdavError("WEBDAV_TIMEOUT", "synthetic timeout"),
        None,
    ]
    host, _backup, _c, _s = _fake_host(
        tmp_path / "recover",
        client=client,
        decider=_safe_relation,
        check_retry_delays=(0.01, 0.02, 0.03),
    )
    try:
        host.start_startup_check()
        status = _wait_check(
            host, lambda value: value["state"] == "complete"
        )
        assert status["attempts"] == 3
        assert status["classification"] == "safe_same_source"
        assert status["error_code"] is None
        assert client.list_calls == 3
        assert client.uploads == []
    finally:
        host.retire()


def test_real_loopback_404_and_401_zero_writes_no_mkcol(tmp_path):
    # Missing collection: 404 is classified and never creates a directory.
    (tmp_path / "missing").mkdir()
    (tmp_path / "auth").mkdir()
    with webdav_support.running_server(
        tmp_path / "missing", collection=False
    ) as (state, cert, port):
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password,
        )
        host, backup, _store = _real_host(tmp_path / "missing", endpoint, state, cert, port)
        try:
            host.start_startup_check()
            status = _wait_check(
                host, lambda value: value["state"] == "error"
            )
            assert status["classification"] == "collection_missing"
            assert status["code"] == "WEBDAV_COLLECTION_FAILED"
            assert status["attempts"] == 1
            assert _methods(state) == ["PROPFIND"]
            assert not (state.root / "dav").exists()
            assert backup.calls == 0
        finally:
            host.retire()

    # Wrong credentials: 401 is one attempt, no retry loop, no writes.
    with webdav_support.running_server(tmp_path / "auth") as (
        state,
        cert,
        port,
    ):
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password + "-wrong",
        )
        host, backup, _store = _real_host(tmp_path / "auth", endpoint, state, cert, port)
        try:
            started = host.start_startup_check()
            assert started is not None
            status = _wait_check(
                host,
                lambda value: value["state"] not in {"pending", "checking", "retry_wait"},
                label="401 terminal",
            )
            assert status["state"] == "error", status
            assert status["classification"] == "auth_failed"
            assert status["code"] == "WEBDAV_AUTH_FAILED"
            assert status["attempts"] == 1
            assert _methods(state) == ["PROPFIND"]
            assert backup.calls == 0
        finally:
            host.retire()


def test_listing_completeness_199_200_201_xml_limit_and_mixed_objects(
    tmp_path, monkeypatch
):
    (tmp_path / "server").mkdir()
    with webdav_support.running_server(tmp_path / "server") as (
        state,
        cert,
        port,
    ):
        client = webdav_support.make_client(state, cert, port)
        dav = state.root / "dav"
        for count in (199, 200, 201):
            for path in list(dav.iterdir()):
                if path.is_file():
                    path.unlink()
            for index in range(count):
                if index == 0 and count == 201:
                    # Keep one deterministic oldest-looking id hidden by sort.
                    snapshot = "0" * 32
                else:
                    snapshot = f"{index + 1:032x}"
                name = (
                    "kgm-backup-20261231T120000Z-" + snapshot + ".kgmbackup"
                )
                (dav / name).write_bytes(b"x")
            listing = client.inspect_collection()
            assert listing.raw_valid_count == count
            assert listing.visible_count == min(count, 200)
            assert listing.truncated is (count > 200)
            assert listing.complete is (count <= 200)
            legacy = client.list_versions()
            assert len(legacy) == min(count, 200)
            if count > 200:
                assert getattr(legacy, "truncated", False) is True
                assert getattr(legacy, "raw_count", None) == count
            else:
                assert not getattr(legacy, "truncated", False)

        # Mixed directory: only valid final objects are displayed; partial,
        # foreign and nested entries are marked and never deleted.
        for path in list(dav.iterdir()):
            if path.is_file():
                path.unlink()
        valid = dav / (
            "kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup"
        )
        valid.write_bytes(b"x")
        partial = dav / (
            "kgm-partial-" + "b" * 32 + ".kgmbackup.partial"
        )
        partial.write_bytes(b"partial")
        foreign = dav / "notes.txt"
        foreign.write_text("foreign", encoding="utf-8")
        nested = dav / "nested"
        nested.mkdir()
        listing = client.inspect_collection()
        assert listing.raw_valid_count == 1
        assert listing.visible_count == 1
        assert listing.complete is True
        assert listing.partial_count == 1
        assert listing.unknown_count >= 2
        assert [item.name for item in listing.versions] == [valid.name]
        assert [item.name for item in client.list_versions()] == [valid.name]
        assert partial.exists() and foreign.exists() and nested.exists()

        # XML response boundary: exactly 2 MiB is accepted, one byte over is
        # rejected as WEBDAV_RESPONSE_INVALID without creating/writing.
        def padded_body(size: int) -> bytes:
            head = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<d:multistatus xmlns:d="DAV:"><d:response>'
                b"<d:href>/dav/</d:href><d:propstat><d:prop>"
                b"<d:resourcetype><d:collection/></d:resourcetype>"
                b"</d:prop><d:status>HTTP/1.1 200 OK</d:status>"
                b"</d:propstat></d:response>"
            )
            tail = b"</d:multistatus>"
            pad = size - len(head) - len(tail)
            assert pad >= 0
            return head + (b" " * pad) + tail

        current = {"body": padded_body(1024)}
        original_propfind = webdav_support.WebdavHandler.do_PROPFIND

        def override_propfind(handler):
            handler.state.record("PROPFIND", handler.path, handler.headers)
            handler._send(
                207,
                current["body"],
                {"Content-Type": "application/xml; charset=utf-8"},
            )

        monkeypatch.setattr(
            webdav_support.WebdavHandler, "do_PROPFIND", override_propfind
        )
        current["body"] = padded_body(wb.MAX_MULTISTATUS_BYTES)
        at_limit = client.inspect_collection()
        assert at_limit.complete is True
        assert at_limit.raw_valid_count == 0
        current["body"] = padded_body(wb.MAX_MULTISTATUS_BYTES + 1)
        with pytest.raises(wb.WebdavError) as over:
            client.inspect_collection()
        assert over.value.code == "WEBDAV_RESPONSE_INVALID"
        current["body"] = padded_body(512)
        assert client.inspect_collection().complete is True
        # Restore handler for any trailing cleanup (monkeypatch also restores).
        monkeypatch.setattr(
            webdav_support.WebdavHandler, "do_PROPFIND", original_propfind
        )


def test_truncated_listing_missing_key_parent_is_blocked_without_decision(
    tmp_path,
):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    store = _EndpointStore(endpoint)
    ledger = _FakeLedger()
    host_scope_target = cs.target_key("webdav", endpoint.url, endpoint.username)
    ledger.state["scopes"] = {
        "scope": {
            "device_id": ledger.state["device_id"],
            "profile_id": ledger.state["profile_id"],
            "generation": ledger.state["generation"],
            "target_kind": "webdav",
            "target": host_scope_target,
            "config_generation": "c1",
            "coverage": {"snapshot_id": "b" * 32},
        }
    }
    visible = tuple(
        wb.WebdavVersion(
            name=(
                "kgm-backup-20261231T120000Z-"
                + f"{index + 1:032x}"
                + ".kgmbackup"
            ),
            size=10,
            modified_at=None,
        )
        for index in range(200)
    )
    listing = wb.CollectionListing(
        versions=visible,
        complete=False,
        raw_valid_count=201,
        truncated=True,
    )

    class TruncatedClient(_FakeClient):
        def list_versions(self):
            self.list_calls += 1
            return listing

        def inspect_collection(self, *, cancel=None, timeout=None):
            return listing

    def forbidden_decider(_context):
        raise AssertionError("incomplete listing must not call decider")

    client = TruncatedClient()
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        continuity_store=ledger,
        webdav_relation_decider=forbidden_decider,
    )
    try:
        host.start_startup_check()
        status = _wait_check(
            host,
            lambda value: value["state"] not in {"checking", "retry_wait"},
        )
        assert status["state"] == "blocked"
        assert status["classification"] == "list_incomplete"
        assert status["code"] == "WEBDAV_LIST_INCOMPLETE"
        assert status["complete"] is False
        assert status["truncated"] is True
        assert status["raw_valid_count"] == 201
        assert status["visible_count"] == 200
        assert status["missing_key_parent"] is True
        assert backup.calls == 0
        assert client.uploads == []
    finally:
        host.retire()


def test_config_change_invalidates_late_check_and_starts_new_check(tmp_path):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    store = _EndpointStore(endpoint)
    client = _FakeClient()
    first_started = threading.Event()
    first_release = threading.Event()
    old_returned = threading.Event()
    calls = {"n": 0}
    lock = threading.Lock()

    def hook(call_no, _client):
        with lock:
            calls["n"] += 1
            order = calls["n"]
        if order == 1:
            first_started.set()
            assert first_release.wait(10.0)
            old_returned.set()
            return [
                wb.WebdavVersion(
                    name="kgm-backup-20261231T120000Z-" + "1" * 32 + ".kgmbackup",
                    size=99,
                    modified_at=None,
                )
            ]
        return []

    client.list_hook = hook
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=_safe_relation,
    )
    try:
        host.start_startup_check()
        assert first_started.wait(10.0)
        first_id = host.webdav_check_status()["check_id"]
        saved = host.save_webdav_config(
            url="https://dav.example/backup/",
            username="teacher",
            password="new-secret",
        )
        assert saved["ok"] is True
        second = _wait_check(
            host,
            lambda value: value["state"] == "complete",
            label="post-config check",
        )
        assert second["check_id"] != first_id
        assert second["classification"] == "safe_same_source"
        assert second["raw_valid_count"] == 0
        first_release.set()
        assert old_returned.wait(10.0)
        _wait_check_thread_exit(first_id)
        after = host.webdav_check_status()
        assert after["check_id"] == second["check_id"]
        assert after["raw_valid_count"] == 0
        assert after["visible_count"] == 0
        assert backup.calls == 0
        assert client.uploads == []
        assert client.ensure_calls == 1
    finally:
        first_release.set()
        host.retire()


def test_refresh_supersedes_inflight_check_and_retire_cancels_owned_check(
    tmp_path,
):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    store = _EndpointStore(endpoint)
    client = _FakeClient()
    first_started = threading.Event()
    first_release = threading.Event()
    second_started = threading.Event()
    second_release = threading.Event()
    call_count = {"n": 0}

    def hook(call_no, _client):
        with client.lock:
            call_count["n"] += 1
            order = call_count["n"]
        if order == 1:
            first_started.set()
            assert first_release.wait(10.0)
            return []
        if order == 2:
            second_started.set()
            assert second_release.wait(10.0)
            return []
        return []

    client.list_hook = hook
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=_safe_relation,
    )
    refresh_result = {}
    refresh_errors = []
    try:
        host.start_startup_check()
        assert first_started.wait(10.0)
        first_id = host.webdav_check_status()["check_id"]

        def refresh():
            try:
                refresh_result["listing"] = host.webdav_list_versions()
            except BaseException as exc:  # noqa: BLE001
                refresh_errors.append(
                    f"{getattr(exc, 'code', '')}:{exc}"
                )

        refresher = threading.Thread(target=refresh, daemon=True)
        refresher.start()
        assert second_started.wait(10.0)
        second_id = host.webdav_check_status()["check_id"]
        assert second_id != first_id
        # Release the old request first: its late answer must be discarded.
        first_release.set()
        _wait_check_thread_exit(first_id)
        assert host.webdav_check_status()["check_id"] == second_id
        # Retire while the current refresh is still held: retire is bounded
        # and cancels only its own host's activity.
        t0 = time.monotonic()
        host.retire()
        assert time.monotonic() - t0 < 2.0
        assert host.webdav_check_status()["state"] == "not_started"
        second_release.set()
        refresher.join(timeout=10.0)
        assert not refresher.is_alive()
        assert refresh_errors
        assert "HOST_RETIRED" in refresh_errors[0] or "WEBDAV" in refresh_errors[0]
        assert backup.calls == 0
        assert client.uploads == []
    finally:
        first_release.set()
        second_release.set()
        host.retire()


def test_schedule_gate_default_blocked_and_safe_one_catch_up_manual_separate(
    tmp_path,
):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    old_success = _utc_now() - timedelta(hours=10)

    # Default unknown relation: check can list but never writes/advances plan.
    client = _FakeClient()
    schedule_store = _webdav_schedule(
        tmp_path / "blocked", last_success_at=old_success
    )
    before = schedule_store.load().as_record()
    host, backup, _c, _s = _fake_host(
        tmp_path / "blocked",
        client=client,
        schedule_store=schedule_store,
    )
    try:
        listing = host.webdav_list_versions()
        assert listing["versions"] == []
        status = host.webdav_check_status()
        assert status["state"] == "blocked"
        assert status["classification"] == "needs_wd3"
        assert host._run_schedule_tick(now=_utc_now()) is None
        assert backup.calls == 0
        assert client.uploads == []
        assert schedule_store.load().as_record() == before
        with pytest.raises(mh.MaintenanceHostError) as blocked:
            host.start_webdav_backup(
                request_id="manual-blocked-default",
                password=None,
                explicit_plaintext=True,
            )
        assert blocked.value.code == "WEBDAV_CHECK_BLOCKED"
        assert backup.calls == 0
        assert client.uploads == []
        assert schedule_store.load().as_record() == before
    finally:
        host.retire()

    # Explicit trusted verdict: caught-up due plan publishes at most once;
    # manual backup after the safe check does not advance the schedule.
    client = _FakeClient()
    schedule_store = _webdav_schedule(
        tmp_path / "safe", last_success_at=old_success
    )
    host, backup, _c, _s = _fake_host(
        tmp_path / "safe",
        client=client,
        decider=_safe_relation,
        schedule_store=schedule_store,
    )
    try:
        host.webdav_list_versions()
        status = host.webdav_check_status()
        assert status["state"] == "complete"
        assert status["classification"] == "safe_same_source"
        before = schedule_store.load().as_record()
        plan = host._run_schedule_tick(now=_utc_now())
        assert plan == {"mode": "full", "reason": "catch_up"}
        op = _wait_phase(
            host,
            [
                item["request_id"]
                for item in host._ops.values()
                if item.get("_scheduled")
            ][0],
            {"completed", "error"},
        )
        assert op["phase"] == "completed", op
        assert len(client.uploads) == 1
        assert schedule_store.load().last_success_name == client.uploads[0]["name"]
        assert schedule_store.load().last_success_at != before["last_success_at"]
        # Next tick is early -> zero requests/uploads.
        assert host._run_schedule_tick(now=_utc_now()) is None
        assert len(client.uploads) == 1
        # Manual backup succeeds under the same safe check and leaves plan.
        plan_after = schedule_store.load().as_record()
        manual_ref = host.start_webdav_backup(
            request_id="manual-after-safe",
            password=None,
            explicit_plaintext=True,
        )
        manual = _wait_phase(
            host, manual_ref["request_id"], {"completed", "error"}
        )
        assert manual["phase"] == "completed", manual
        assert len(client.uploads) == 2
        assert schedule_store.load().as_record() == plan_after
        # A fresh check after our own uploads still has no new foreign point;
        # the next due tick remains gated only by current revision/date.
        assert host.webdav_check_status()["state"] == "complete"
    finally:
        host.retire()


def test_manual_publish_refused_while_scheduled_publish_in_flight(tmp_path):
    now = _utc_now()
    client = _FakeClient()
    backup = _FakeBackup()
    schedule_store = _webdav_schedule(
        tmp_path, last_success_at=now - timedelta(hours=5)
    )
    host, _b, _c, _s = _fake_host(
        tmp_path,
        client=client,
        backup=backup,
        decider=_safe_relation,
        schedule_store=schedule_store,
    )
    try:
        host.webdav_list_versions()
        backup.gate.clear()
        backup.entered.clear()
        plan = host._run_schedule_tick(now=now)
        assert plan is not None
        assert backup.entered.wait(10.0)
        with pytest.raises(mh.MaintenanceHostError) as busy:
            host.start_webdav_backup(
                request_id="manual-while-scheduled",
                password=None,
                explicit_plaintext=True,
            )
        assert busy.value.code == "WEBDAV_BUSY"
        assert len(client.uploads) == 0
        backup.gate.set()
        scheduled = _wait_phase(
            host,
            [
                item["request_id"]
                for item in host._ops.values()
                if item.get("_scheduled")
            ][0],
            {"completed", "error"},
        )
        assert scheduled["phase"] == "completed", scheduled
        assert len(client.uploads) == 1
    finally:
        backup.gate.set()
        host.retire()


def test_n1_strict_listing_rejects_nondav_errors_and_missing_fields(
    tmp_path, monkeypatch
):
    (tmp_path / "server").mkdir()
    with webdav_support.running_server(tmp_path / "server") as (
        state,
        cert,
        port,
    ):
        _instrument_state(state)
        client = webdav_support.make_client(state, cert, port)
        name = (
            "kgm-backup-20261225T080000Z-" + "a" * 32 + ".kgmbackup"
        )

        def ms(content: str) -> bytes:
            return (
                '<D:multistatus xmlns:D="DAV:">'
                + content
                + "</D:multistatus>"
            ).encode("utf-8")

        parent = (
            "<D:response><D:href>/dav/</D:href><D:propstat><D:prop>"
            "<D:resourcetype><D:collection/></D:resourcetype></D:prop>"
            "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
        )
        file = (
            "<D:response><D:href>/dav/"
            + name
            + "</D:href><D:propstat><D:prop><D:resourcetype/>"
            "<D:getcontentlength>1024</D:getcontentlength></D:prop>"
            "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
        )
        samples = [
            ("empty", ms(parent), 207, None, True),
            ("normal", ms(parent + file), 207, None, False),
            (
                "nondav",
                b"<html><body>offline</body></html>",
                200,
                "WEBDAV_RESPONSE_INVALID",
                None,
            ),
            (
                "collection403",
                ms(
                    "<D:response><D:href>/dav/</D:href>"
                    "<D:status>HTTP/1.1 403 Forbidden</D:status></D:response>"
                ),
                207,
                "WEBDAV_AUTH_FAILED",
                None,
            ),
            (
                "nohref",
                ms(parent + "<D:response/>"),
                207,
                "WEBDAV_RESPONSE_INVALID",
                None,
            ),
            (
                "partialresult",
                ms(parent + file.replace("200 OK", "403 Forbidden")),
                207,
                "WEBDAV_RESPONSE_INVALID",
                None,
            ),
            (
                "no-size",
                ms(parent + file.replace("1024", "unknown")),
                207,
                "WEBDAV_RESPONSE_INVALID",
                None,
            ),
            (
                "no-collection",
                ms(file),
                207,
                "WEBDAV_RESPONSE_INVALID",
                None,
            ),
            (
                "truncated-xml",
                ms(parent + file)[:-12],
                207,
                "WEBDAV_RESPONSE_INVALID",
                None,
            ),
        ]
        current = {
            "status": 207,
            "body": b"",
        }

        def override_propfind(handler):
            handler.state.record(
                "PROPFIND", handler.path, handler.headers
            )
            handler._send(
                current["status"],
                current["body"],
                {"Content-Type": "application/xml"},
            )

        monkeypatch.setattr(
            webdav_support.WebdavHandler, "do_PROPFIND", override_propfind
        )
        for tag, body, status, error_code, expected_empty in samples:
            current["status"] = status
            current["body"] = body
            if error_code is not None:
                with pytest.raises(wb.WebdavError) as caught:
                    client.inspect_collection(timeout=5)
                assert caught.value.code == error_code, (tag, caught.value.code)
            else:
                listing = client.inspect_collection(timeout=5)
                assert listing.complete is True, tag
                assert listing.empty is expected_empty, tag
                assert listing.raw_valid_count == (0 if tag == "empty" else 1)
        with state.lock:
            requests_seen = [dict(item) for item in state.requests]
        assert len(requests_seen) == len(samples)
        assert all(
            item["method"] == "PROPFIND"
            and (item.get("depth") or "").strip() == "1"
            for item in requests_seen
        )

        # Even a positive relation decider must never see or allow a malformed
        # response; the check must end in a distinct error with zero writes.
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password,
        )
        decider_calls = []

        def forbidden_decider(_context):
            decider_calls.append(1)
            return {"verdict": "safe_same_source"}

        host, backup, _store = _real_host(
            tmp_path,
            endpoint,
            state,
            cert,
            port,
            decider=forbidden_decider,
        )
        try:
            current["status"] = 200
            current["body"] = b"<html><body>not dav</body></html>"
            host.start_startup_check()
            status = _wait_check(
                host,
                lambda value: value["state"] not in {"pending", "checking"},
            )
            assert status["state"] == "error"
            assert status["classification"] == "response_invalid"
            assert status["code"] == "WEBDAV_RESPONSE_INVALID"
            assert status["complete"] is not True
            assert status["empty"] is not True
            assert decider_calls == []
            assert backup.calls == 0
            with pytest.raises(mh.MaintenanceHostError):
                host.start_webdav_backup(
                    request_id="n1-invalid-response",
                    password=None,
                    explicit_plaintext=True,
                )
            assert backup.calls == 0
        finally:
            host.retire()

    # A TypeError from inside inspect_collection must not trigger a second
    # request/fallback; the check fails once with zero writes.
    class TypeErrorClient(_FakeClient):
        def __init__(self):
            super().__init__()
            self.inspect_calls = 0

        def inspect_collection(self, *, cancel=None, timeout=None):
            self.inspect_calls += 1
            raise TypeError("synthetic internal type error")

    client = TypeErrorClient()
    host, backup, _c, _s = _fake_host(
        tmp_path,
        client=client,
        decider=_safe_relation,
    )
    try:
        host.start_startup_check()
        status = _wait_check(
            host,
            lambda value: value["state"] not in {"pending", "checking"},
        )
        assert status["state"] == "error"
        assert status["attempts"] == 1
        assert client.inspect_calls == 1
        assert client.list_calls == 0
        assert client.uploads == []
        assert backup.calls == 0
    finally:
        host.retire()


def test_n2_schedule_revision_change_invalidates_held_check_and_requires_new(
    tmp_path,
):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    store = _EndpointStore(endpoint)
    client = _FakeClient()
    first_started = threading.Event()
    first_release = threading.Event()
    first_returned = threading.Event()
    call_count = {"n": 0}

    def hook(call_no, _client):
        with client.lock:
            call_count["n"] += 1
            order = call_count["n"]
        if order == 1:
            first_started.set()
            assert first_release.wait(10.0)
            first_returned.set()
            return []
        return list(client.versions)

    client.list_hook = hook
    schedule_store = _webdav_schedule(
        tmp_path,
        last_success_at=_utc_now() - timedelta(hours=5),
    )
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        schedule_store=schedule_store,
        webdav_relation_decider=_safe_relation,
    )
    try:
        host.start_startup_check()
        assert first_started.wait(10.0)
        old_id = host.webdav_check_status()["check_id"]
        assert host.webdav_check_status()["state"] == "checking"
        saved = host.set_backup_schedule(
            {"enabled": False, "destination": "webdav"}
        )
        assert saved["schedule"]["enabled"] is False
        assert saved["schedule"]["interval_hours"] == 1
        assert schedule_store.load().revision == 18
        assert host.webdav_check_status()["state"] == "not_started"
        # Disabled plan tick makes no request/write and no check comes back
        # from the old held response after release.
        assert host._run_schedule_tick(now=_utc_now()) is None
        assert backup.calls == 0
        assert client.uploads == []
        assert schedule_store.load().failure_count == 0

        first_release.set()
        assert first_returned.wait(10.0)
        _wait_check_thread_exit(old_id)
        assert host.webdav_check_status()["state"] == "not_started"
        assert client.uploads == []
        assert backup.calls == 0

        # Re-enabling advances the revision again and needs a fresh check;
        # old check IDs/results cannot be reused.
        again = host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "webdav",
                "local_time": "18:00",
                "interval_hours": 1,
            }
        )
        assert again["schedule"]["enabled"] is True
        assert schedule_store.load().revision == 19
        host.start_startup_check()
        new_status = _wait_check(
            host,
            lambda value: value["state"] == "complete",
            label="new schedule-bound check",
        )
        assert new_status["check_id"] != old_id
        assert new_status["classification"] == "safe_same_source"
        assert backup.calls == 0
        plan = host._run_schedule_tick(now=_utc_now())
        assert plan == {"mode": "full", "reason": "catch_up"}
        op = _wait_phase(
            host,
            [
                item["request_id"]
                for item in host._ops.values()
                if item.get("_scheduled")
            ][0],
            {"completed", "error"},
        )
        assert op["phase"] == "completed", op
        assert len(client.uploads) == 1

        # A direct persisted schedule mutation (without setter) is caught by
        # the binding recheck too; the old safe result is invalidated.
        mutated = schedule_store.load()
        mutated.enabled = False
        mutated.revision = 20
        schedule_store.save(mutated)
        with pytest.raises(mh.MaintenanceHostError):
            host._precheck_webdav_publish()
        after_mutation = host.webdav_check_status()
        assert after_mutation["check_id"] != new_status["check_id"]
        assert len(client.uploads) == 1
    finally:
        first_release.set()
        host.retire()


def test_n3_pending_publication_blocks_precheck_manual_and_scheduled(tmp_path):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    target = cs.target_key("webdav", endpoint.url, endpoint.username)
    ledger = _FakeLedger()
    ledger.state["scopes"] = {}
    ledger.state["operations"] = {
        "pending-op": {
            "operation_id": "pending-op",
            "kind": "backup",
            "category": "webdav",
            "stage": "pending_result",
            "device_id": ledger.state["device_id"],
            "profile_id": ledger.state["profile_id"],
            "generation": ledger.state["generation"],
            "target": target,
            "config_generation": "c1",
        }
    }
    before_state = json.loads(json.dumps(ledger.state))
    schedule_store = _webdav_schedule(
        tmp_path,
        last_success_at=_utc_now() - timedelta(hours=5),
    )
    schedule_before = schedule_store.load().as_record()
    client = _FakeClient()
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=_EndpointStore(endpoint),
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        schedule_store=schedule_store,
        continuity_store=ledger,
        webdav_relation_decider=_safe_relation,
    )
    try:
        host.start_startup_check()
        status = _wait_check(
            host, lambda value: value["state"] == "complete"
        )
        assert status["classification"] == "safe_same_source"
        # The check itself must not write ledger success/coverage.
        assert ledger.state == before_state

        with pytest.raises(mh.MaintenanceHostError) as blocked:
            host._precheck_webdav_publish()
        assert blocked.value.code == "WEBDAV_PUBLISH_PENDING"
        assert ledger.state == before_state

        with pytest.raises(mh.MaintenanceHostError) as manual:
            host.start_webdav_backup(
                request_id="n3-manual",
                password=None,
                explicit_plaintext=True,
            )
        assert manual.value.code == "WEBDAV_PUBLISH_PENDING"
        assert backup.calls == 0
        assert client.uploads == []
        assert ledger.state == before_state

        assert host._run_schedule_tick(now=_utc_now()) is None
        assert backup.calls == 0
        assert client.uploads == []
        assert schedule_store.load().as_record() == schedule_before
        assert ledger.state == before_state

        # uploading is also unresolved and blocks; confirmed/stale are not.
        ledger.state = json.loads(json.dumps(before_state))
        ledger.state["operations"]["pending-op"]["stage"] = "uploading"
        with pytest.raises(mh.MaintenanceHostError) as uploading:
            host._precheck_webdav_publish()
        assert uploading.value.code == "WEBDAV_PUBLISH_PENDING"
        for terminal in ("confirmed", "failed", "canceled", "stale", "superseded"):
            ledger.state = json.loads(json.dumps(before_state))
            ledger.state["operations"]["pending-op"]["stage"] = terminal
            host._precheck_webdav_publish()  # not blocked by terminal stage

        # A different target/config scope is unaffected by the pending op.
        other_endpoint = WebdavEndpoint(
            url="https://dav.example/other/",
            username="teacher",
            password="secret",
        )
        other_client = _FakeClient()
        other_backup = _FakeBackup()
        other_host = mh.MaintenanceHost(
            backup_service=other_backup,
            restore_core=None,
            webdav_store=_EndpointStore(other_endpoint, generation="c2"),
            webdav_client_factory=lambda _endpoint: other_client,
            webdav_work_root=tmp_path / "other-work",
            continuity_store=ledger,
            webdav_relation_decider=_safe_relation,
        )
        try:
            ledger.state = json.loads(json.dumps(before_state))
            other_host.start_startup_check()
            other_status = _wait_check(
                other_host, lambda value: value["state"] == "complete"
            )
            assert other_status["classification"] == "safe_same_source"
            other_host._precheck_webdav_publish()
            assert other_backup.calls == 0
            assert other_client.uploads == []
        finally:
            other_host.retire()
    finally:
        host.retire()


def test_r2_scope_generation_change_invalidates_inflight_check(tmp_path):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    store = _EndpointStore(endpoint)

    # 1) Real ledger-like sync_archive changes profile/generation while the
    # Depth 1 response is held.  The old response must not complete or sync
    # the ledger back to the old scope.
    ledger = _FakeLedger()
    old_profile = ledger.state["profile_id"]
    old_generation = ledger.state["generation"]
    client = _FakeClient()
    started = threading.Event()
    release = threading.Event()

    def hook(call_no, _client):
        if call_no == 1:
            started.set()
            assert release.wait(10.0)
            return []
        return list(client.versions)

    client.list_hook = hook
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "held-work",
        continuity_store=ledger,
        webdav_relation_decider=_safe_relation,
    )
    try:
        host.start_startup_check()
        assert started.wait(10.0)
        old_id = host.webdav_check_status()["check_id"]
        assert host.webdav_check_status()["state"] == "checking"
        assert ledger.state["profile_id"] == old_profile
        assert ledger.state["generation"] == old_generation
        ledger.sync_archive("e" * 32, observed_n=0)
        assert ledger.state["profile_id"] == "e" * 32
        assert ledger.state["generation"] != old_generation
        generation_after_sync = ledger.state["generation"]

        release.set()
        _wait_check_thread_exit(old_id)
        after = host.webdav_check_status()
        assert not (
            after.get("check_id") == old_id
            and after["state"] == "complete"
            and after.get("classification") == "safe_same_source"
        )
        assert after["state"] == "not_started"
        assert ledger.state["profile_id"] == "e" * 32
        assert ledger.state["generation"] == generation_after_sync
        assert ledger.state["generation"] != old_generation
        assert backup.calls == 0
        assert client.uploads == []
    finally:
        release.set()
        host.retire()

    # 2) Scope changes from inside the trusted decider after listing and
    # before the classification result is committed: the result is discarded.
    ledger2 = _FakeLedger()
    old_generation2 = ledger2.state["generation"]
    client2 = _FakeClient()
    decider_calls = {"n": 0}

    def rotating_decider(_context):
        decider_calls["n"] += 1
        ledger2.sync_archive("e" * 32, observed_n=0)
        return {"verdict": "safe_same_source", "reason": "explicit"}

    backup2 = _FakeBackup()
    host2 = mh.MaintenanceHost(
        backup_service=backup2,
        restore_core=None,
        webdav_store=_EndpointStore(endpoint),
        webdav_client_factory=lambda _endpoint: client2,
        webdav_work_root=tmp_path / "decider-work",
        continuity_store=ledger2,
        webdav_relation_decider=rotating_decider,
    )
    try:
        host2.start_startup_check()
        _wait_until(
            lambda: not any(
                thread.name.startswith("maintenance-webdav-check-")
                and thread.is_alive()
                for thread in threading.enumerate()
            ),
            label="decider scope rotation worker exit",
        )
        status2 = host2.webdav_check_status()
        assert decider_calls["n"] == 1
        assert status2["state"] == "not_started"
        assert ledger2.state["generation"] != old_generation2
        assert backup2.calls == 0
        assert client2.uploads == []
    finally:
        host2.retire()

    # 3) Scope changes while waiting for a retry: no later attempt/network or
    # completion may happen under the old scope.
    ledger3 = _FakeLedger()
    old_generation3 = ledger3.state["generation"]
    client3 = _FakeClient()
    first_error = threading.Event()

    def timeout_hook(call_no, _client):
        if call_no == 1:
            first_error.set()
            raise wb.WebdavError("WEBDAV_TIMEOUT", "synthetic timeout")
        return list(client3.versions)

    client3.list_hook = timeout_hook
    backup3 = _FakeBackup()
    host3 = mh.MaintenanceHost(
        backup_service=backup3,
        restore_core=None,
        webdav_store=_EndpointStore(endpoint),
        webdav_client_factory=lambda _endpoint: client3,
        webdav_work_root=tmp_path / "retry-work",
        continuity_store=ledger3,
        webdav_relation_decider=_safe_relation,
        check_retry_delays=(0.05,),
    )
    try:
        host3.start_startup_check()
        assert first_error.wait(10.0)
        retry_status = _wait_check(
            host3,
            lambda value: value["state"] == "retry_wait",
            label="retry wait",
        )
        old_id3 = retry_status["check_id"]
        ledger3.sync_archive("e" * 32, observed_n=0)
        assert ledger3.state["generation"] != old_generation3
        _wait_check_thread_exit(old_id3)
        assert host3.webdav_check_status()["state"] == "not_started"
        assert client3.list_calls == 1
        assert backup3.calls == 0
        assert client3.uploads == []
        assert ledger3.state["generation"] != old_generation3
    finally:
        host3.retire()


def test_r3_current_endpoint_generation_target_or_read_failure_invalidates(
    tmp_path,
):
    base_url = "https://dav.example/backup/"
    username = "teacher"

    def run_case(name, mutate):
        endpoint = WebdavEndpoint(
            url=base_url,
            username=username,
            password=f"secret-{name}-epoch1",
            config_generation="epoch-1",
        )
        store = _EndpointStore(endpoint)
        client = _FakeClient()
        started = threading.Event()
        release = threading.Event()

        def hook(call_no, _client):
            if call_no == 1:
                started.set()
                assert release.wait(10.0)
                return []
            return list(client.versions)

        client.list_hook = hook
        backup = _FakeBackup()
        host = mh.MaintenanceHost(
            backup_service=backup,
            restore_core=None,
            webdav_store=store,
            webdav_client_factory=lambda _endpoint: client,
            webdav_work_root=tmp_path / f"work-{name}",
            webdav_relation_decider=_safe_relation,
        )
        try:
            host.start_startup_check()
            assert started.wait(10.0)
            old_id = host.webdav_check_status()["check_id"]
            assert host.webdav_check_status()["state"] == "checking"
            mutate(store)
            release.set()
            _wait_check_thread_exit(old_id)
            status = host.webdav_check_status()
            assert not (
                status.get("check_id") == old_id
                and status["state"] == "complete"
                and status.get("classification") == "safe_same_source"
            ), (name, status)
            assert status["state"] == "not_started", (name, status)
            assert client.list_calls == 1, name
            assert client.ensure_calls == 0, name
            assert client.uploads == [], name
            assert backup.calls == 0, name
            encoded = json.dumps(status, ensure_ascii=False)
            assert "secret-" not in encoded and "epoch1" not in encoded
            assert "epoch-1" not in encoded and "epoch-2" not in encoded
        finally:
            release.set()
            host.retire()

    # Same URL/username, new config generation returned only by store.load.
    def rotate_generation(store):
        store.loaded = WebdavEndpoint(
            url=base_url,
            username=username,
            password="secret-generation-epoch2",
            config_generation="epoch-2",
        )

    run_case("generation", rotate_generation)

    # Same URL/config generation but changed target path/URL.
    def change_target(store):
        store.loaded = WebdavEndpoint(
            url="https://dav.example/other/",
            username=username,
            password="secret-target-epoch1",
            config_generation="epoch-1",
        )

    run_case("target", change_target)

    # Current target becomes unreadable at recheck time.
    def break_target(store):
        def fail_load():
            raise wc.WebdavCredentialError(
                "WEBDAV_STORE_UNREADABLE", "synthetic unreadable target"
            )

        store.load = fail_load

    run_case("unreadable", break_target)


def test_prepublish_relist_blocks_new_point_and_weak_self_name_match(tmp_path):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    client = _FakeClient()
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=_EndpointStore(endpoint),
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=_safe_relation,
    )
    try:
        host.webdav_list_versions()
        assert host.webdav_check_status()["classification"] == "safe_same_source"
        # A new remote point appearing after the check must stop before write.
        foreign = wb.WebdavVersion(
            name="kgm-backup-20261231T120000Z-" + "f" * 32 + ".kgmbackup",
            size=17,
            modified_at=None,
        )
        client.versions.append(foreign)
        ref = host.start_webdav_backup(
            request_id="new-point-before-publish",
            password=None,
            explicit_plaintext=True,
        )
        blocked = _wait_phase(host, ref["request_id"], {"completed", "error"})
        assert blocked["phase"] == "error"
        assert blocked["error"]["code"] == "WEBDAV_CHECK_BLOCKED"
        assert client.uploads == []

        # First clean publish succeeds with a sha256 proof; its confirmed
        # entry is remembered with exact size, never by weak name alone.
        client.versions.remove(foreign)
        first = host.start_webdav_backup(
            request_id="first-confirmed-publish",
            password=None,
            explicit_plaintext=True,
        )
        first_status = _wait_phase(
            host, first["request_id"], {"completed", "error"}
        )
        assert first_status["phase"] == "completed", first_status
        assert len(client.uploads) == 1
        published_name = client.uploads[0]["name"]
        published_size = client.uploads[0]["size"]

        # Same name but changed size must not be accepted by name-only logic.
        client.versions = [
            wb.WebdavVersion(
                name=published_name,
                size=published_size + 1,
                modified_at=None,
            )
        ]
        second = host.start_webdav_backup(
            request_id="weak-name-size-drift",
            password=None,
            explicit_plaintext=True,
        )
        drift = _wait_phase(host, second["request_id"], {"completed", "error"})
        assert drift["phase"] == "error"
        assert drift["error"]["code"] == "WEBDAV_CHECK_BLOCKED"
        assert len(client.uploads) == 1
    finally:
        host.retire()


def test_config_without_due_task_starts_check_and_pending_restore_blocks(
    tmp_path,
):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="new-secret",
    )
    store = _EndpointStore(endpoint, configured=False)
    client = _FakeClient()
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=_safe_relation,
    )
    try:
        saved = host.save_webdav_config(
            url="https://dav.example/backup/",
            username="teacher",
            password="new-secret",
        )
        assert saved["ok"] is True
        status = _wait_check(
            host,
            lambda value: value["state"] == "complete",
            label="config-triggered check",
        )
        assert status["classification"] == "safe_same_source"
        assert client.list_calls == 1
        assert client.ensure_calls == 1
        assert client.uploads == []
        assert backup.calls == 0
    finally:
        host.retire()

    # Pending local restore keeps the WebDAV check unstarted (zero requests);
    # recovery-required host likewise refuses startup check.
    ledger = _FakeLedger(restore={"operation_id": "r" * 32})
    pending_client = _FakeClient()
    pending_store = _EndpointStore(endpoint)
    pending_host = mh.MaintenanceHost(
        backup_service=_FakeBackup(),
        webdav_store=pending_store,
        webdav_client_factory=lambda _endpoint: pending_client,
        webdav_work_root=tmp_path / "pending-work",
        continuity_store=ledger,
        webdav_relation_decider=_safe_relation,
    )
    try:
        assert pending_host.start_startup_check() is None
        assert pending_client.list_calls == 0
        assert pending_client.uploads == []
    finally:
        pending_host.retire()

    recovery_host = mh.MaintenanceHost(
        backup_service=_FakeBackup(),
        webdav_store=_EndpointStore(endpoint),
        webdav_client_factory=lambda _endpoint: _FakeClient(),
        webdav_work_root=tmp_path / "recovery-work",
        webdav_relation_decider=_safe_relation,
    )
    try:
        recovery_host._recovery_required = True
        assert recovery_host.start_startup_check() is None
    finally:
        recovery_host.retire()


def test_retire_cancels_inflight_check_and_ignores_late_result(tmp_path):
    endpoint = WebdavEndpoint(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    client = _FakeClient()
    started = threading.Event()
    release = threading.Event()

    def hook(call_no, _client):
        started.set()
        assert release.wait(10.0)
        return [
            wb.WebdavVersion(
                name="kgm-backup-20261231T120000Z-" + "9" * 32 + ".kgmbackup",
                size=1,
                modified_at=None,
            )
        ]

    client.list_hook = hook
    backup = _FakeBackup()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=_EndpointStore(endpoint),
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=_safe_relation,
    )
    try:
        host.start_startup_check()
        assert started.wait(10.0)
        check_id = host.webdav_check_status()["check_id"]
        t0 = time.monotonic()
        host.retire()
        assert time.monotonic() - t0 < 2.0
        assert host.webdav_check_status()["state"] == "not_started"
        release.set()
        _wait_check_thread_exit(check_id)
        assert host.webdav_check_status()["state"] == "not_started"
        with pytest.raises(mh.MaintenanceHostError) as retired:
            host.start_webdav_backup(
                request_id="after-retire",
                password=None,
                explicit_plaintext=True,
            )
        assert retired.value.code == "HOST_RETIRED"
        assert backup.calls == 0
        assert client.uploads == []
    finally:
        release.set()
        host.retire()
