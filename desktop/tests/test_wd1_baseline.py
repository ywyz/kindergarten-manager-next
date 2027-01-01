"""WD1 G2 batch 01 baseline regressions (desktop side).

R2: immediate worker completion before scheduled metadata is visible.
R3: real loopback WebDAV upload evidence strength (ordinary MOVE length vs
same-name digest).  WD0: deterministic two-root order fixture with a gated
Depth-1 list response, real snapshots and real loopback TLS WebDAV transport.

The new R2/R3 assertions are intentionally red on the current dev tree; the
WD0 order fixture and the marked-first R2 control are observable baselines.
No external network, real credentials or DPAPI is used.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest

import backup_chain
import maintenance_host as mh
import test_maintenance_host as host_support
import test_webdav_backup as webdav_support
import wd1_fixtures as fx
from app.local import backup_snapshot
from app.local.backup_snapshot import SnapshotService
from app.local.restore_service import RestoreCore
from app.local.restore_types import MaintenanceHooks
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


def _wait_phase(host, request_id, phases, timeout=15.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            last = result["status"]
            if last["phase"] in phases:
                return last
        time.sleep(0.01)
    raise AssertionError(f"operation {request_id} did not reach {phases}: {last}")


def _host_with_schedule(tmp_path, *, client=None, backup=None):
    host, backup_obj, _core, store, client_obj = host_support.webdav_host(
        tmp_path, client=client, backup=backup or fx.DeterministicWebdavBackup()
    )
    schedule_store = backup_chain.ScheduleStore(tmp_path / "schedule-cred")
    host.schedule_store = schedule_store
    schedule = backup_chain.BackupSchedule(
        enabled=True,
        destination="webdav",
        revision=17,
        encrypted=False,
        interval_hours=6,
    )
    schedule_store.save(schedule)
    return host, backup_obj, store, client_obj, schedule_store


def _capture_scheduled_success(host):
    """Keep the real store write and record the actual revision argument."""
    revisions = []
    original = host._record_scheduled_success

    def observed(name, *args, **kwargs):
        revisions.append(kwargs.get("revision"))
        return original(name, *args, **kwargs)

    host._record_scheduled_success = observed
    return revisions


def test_r2_immediate_worker_success_records_plan_revision_17(tmp_path):
    host, backup, _store, client, schedule_store = _host_with_schedule(tmp_path)
    settlements = _capture_scheduled_success(host)
    started = []
    original_start = host.start_webdav_backup

    def start_then_wait(**kwargs):
        ref = original_start(**kwargs)
        started.append(ref["request_id"])
        status = host_support.wait_phase(
            host, ref["request_id"], {"completed", "error", "cancelled"}
        )
        assert status["phase"] == "completed", status
        return ref

    host.start_webdav_backup = start_then_wait
    try:
        schedule = SimpleNamespace(
            encrypted=False, destination="webdav", revision=17
        )
        ref = host._start_scheduled_backup(schedule, {"mode": "full"})
        assert len(started) == 1
        assert backup.calls == 1
        assert len(client.uploads) == 1
        assert settlements == [17], (
            "expected exactly one scheduled success settlement with revision 17",
            settlements,
        )
        loaded = schedule_store.load()
        expected_name = (
            "kgm-backup-20261119T120000Z-" + "c" * 32 + ".kgmbackup"
        )
        assert loaded.last_success_name == expected_name, (
            "immediate worker completion lost the scheduled success callback",
            loaded.as_public(),
        )
        assert loaded.last_success_destination == "webdav"
        assert loaded.last_success_at is not None
        print(
            "WD1_EVIDENCE "
            + json.dumps(
                {
                    "test": "r2_immediate_worker_first",
                    "request_id": ref["request_id"],
                    "uploads": len(client.uploads),
                    "settlements": settlements,
                    "last_success_name": loaded.last_success_name,
                    "revision": loaded.revision,
                },
                ensure_ascii=False,
            )
        )
    finally:
        host.retire()


def test_r2_marked_first_control_records_once_revision_17(tmp_path):
    host, backup, _store, client, schedule_store = _host_with_schedule(tmp_path)
    settlements = _capture_scheduled_success(host)
    gate = threading.Event()
    original_upload = client.upload

    def gated_upload(*args, **kwargs):
        assert gate.wait(5.0)
        return original_upload(*args, **kwargs)

    client.upload = gated_upload
    try:
        schedule = SimpleNamespace(
            encrypted=False, destination="webdav", revision=17
        )
        ref = host._start_scheduled_backup(schedule, {"mode": "full"})
        gate.set()
        status = _wait_phase(host, ref["request_id"], {"completed", "error"})
        assert status["phase"] == "completed", status
        assert settlements == [17], (
            "marked-first control must settle exactly once with revision 17",
            settlements,
        )
        loaded = schedule_store.load()
        assert loaded.last_success_name == (
            "kgm-backup-20261119T120000Z-" + "c" * 32 + ".kgmbackup"
        )
        assert loaded.last_success_at is not None
        assert len(client.uploads) == 1
        assert backup.calls == 1
        print(
            "WD1_EVIDENCE "
            + json.dumps(
                {
                    "test": "r2_marked_first_control",
                    "request_id": ref["request_id"],
                    "uploads": len(client.uploads),
                    "settlements": settlements,
                    "last_success_name": loaded.last_success_name,
                },
                ensure_ascii=False,
            )
        )
    finally:
        gate.set()
        host.retire()


FIXED_PACKAGE_PAYLOAD = b"WD1-R3-FIXED-PACKAGE-BYTES-0001"
FIXED_SNAPSHOT_ID = "000000000000000000000000000000d4"
FIXED_CREATED_AT = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
FIXED_REMOTE_NAME = (
    "kgm-backup-20261231T120000Z-" + FIXED_SNAPSHOT_ID + ".kgmbackup"
)


def _fixed_package(path: Path) -> Path:
    webdav_support.build_password_package(path, payload=FIXED_PACKAGE_PAYLOAD)
    return path


def test_r3_ordinary_move_length_only_is_not_content_proof(tmp_path):
    with webdav_support.running_server(tmp_path) as (state, cert, port):
        client = webdav_support.make_client(state, cert, port)
        package = _fixed_package(tmp_path / "fixed-r3.kgmbackup")
        package_bytes = package.read_bytes()
        package_sha = hashlib.sha256(package_bytes).hexdigest()
        package_size = len(package_bytes)
        result = client.upload(
            package,
            FIXED_SNAPSHOT_ID,
            created_at=FIXED_CREATED_AT,
        )
        methods = [request["method"] for request in state.requests]
        remote = state.root / "dav" / FIXED_REMOTE_NAME
        remote_bytes = remote.read_bytes()
        assert result.name == FIXED_REMOTE_NAME
        assert result.verified is True
        assert result.already_published is False
        assert package_size == len(remote_bytes) == result.size
        assert hashlib.sha256(remote_bytes).hexdigest() == package_sha
        assert "GET" not in methods
        assert methods.count("HEAD") == 1
        assert "PUT" in methods and "MOVE" in methods
        assert all("GET" not in request["method"] for request in state.requests)
        evidence = {
            "test": "r3_real_move_length_only",
            "name": result.name,
            "package_sha256": package_sha,
            "package_size": package_size,
            "remote_sha256": hashlib.sha256(remote_bytes).hexdigest(),
            "methods": methods,
            "verified": result.verified,
            "proof_kind": getattr(result, "proof_kind", None),
            "proof_remote_sha256": getattr(result, "remote_sha256", None),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))
        # `verified` only confirms remote size (HEAD), not independent content.
        assert getattr(result, "proof_kind", None) == "size_only", evidence
        assert getattr(result, "remote_sha256", None) is None


def test_r3_duplicate_same_bytes_has_sha256_proof(tmp_path):
    with webdav_support.running_server(tmp_path) as (state, cert, port):
        client = webdav_support.make_client(state, cert, port)
        package = _fixed_package(tmp_path / "fixed-r3.kgmbackup")
        package_bytes = package.read_bytes()
        package_sha = hashlib.sha256(package_bytes).hexdigest()
        first = client.upload(
            package,
            FIXED_SNAPSHOT_ID,
            created_at=FIXED_CREATED_AT,
        )
        remote = state.root / "dav" / first.name
        before = remote.read_bytes()
        second = client.upload(
            package,
            FIXED_SNAPSHOT_ID,
            created_at=FIXED_CREATED_AT,
        )
        methods = [request["method"] for request in state.requests]
        get_requests = [
            request
            for request in state.requests
            if request["method"] == "GET"
        ]
        after = remote.read_bytes()
        assert second.already_published is True
        assert second.name == first.name == FIXED_REMOTE_NAME
        assert after == before
        assert len(after) == len(package_bytes) == second.size
        assert hashlib.sha256(after).hexdigest() == package_sha
        assert len(get_requests) == 1
        assert get_requests[0]["path"].endswith(FIXED_REMOTE_NAME)
        evidence = {
            "test": "r3_duplicate_same_bytes",
            "name": second.name,
            "package_sha256": package_sha,
            "package_size": len(package_bytes),
            "remote_size": len(after),
            "remote_sha256": hashlib.sha256(after).hexdigest(),
            "methods": methods,
            "get_count": len(get_requests),
            "get_path": get_requests[0]["path"],
            "already_published": second.already_published,
            "proof_kind": getattr(second, "proof_kind", None),
            "proof_remote_sha256": getattr(second, "remote_sha256", None),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))
        assert getattr(second, "proof_kind", None) == "sha256", evidence
        assert getattr(second, "remote_sha256", None) == package_sha


def test_r3_same_length_different_package_is_collision_not_replaced(tmp_path):
    with webdav_support.running_server(tmp_path) as (state, cert, port):
        client = webdav_support.make_client(state, cert, port)
        first_pkg = _fixed_package(tmp_path / "fixed-r3-first.kgmbackup")
        second_pkg = tmp_path / "fixed-r3-second.kgmbackup"
        second_payload = FIXED_PACKAGE_PAYLOAD[:-1] + b"2"
        assert len(second_payload) == len(FIXED_PACKAGE_PAYLOAD)
        webdav_support.build_password_package(
            second_pkg, payload=second_payload
        )
        first_bytes = first_pkg.read_bytes()
        second_bytes = second_pkg.read_bytes()
        first_sha = hashlib.sha256(first_bytes).hexdigest()
        second_sha = hashlib.sha256(second_bytes).hexdigest()
        assert len(first_bytes) == len(second_bytes)
        assert first_sha != second_sha
        uploaded = client.upload(
            first_pkg,
            FIXED_SNAPSHOT_ID,
            created_at=FIXED_CREATED_AT,
        )
        remote = state.root / "dav" / uploaded.name
        original_remote = remote.read_bytes()
        assert uploaded.name == FIXED_REMOTE_NAME
        assert original_remote == first_bytes
        with pytest.raises(webdav_support.wb.WebdavError) as caught:
            client.upload(
                second_pkg,
                FIXED_SNAPSHOT_ID,
                created_at=FIXED_CREATED_AT,
            )
        methods = [request["method"] for request in state.requests]
        remaining = remote.read_bytes()
        assert caught.value.code == "WEBDAV_VERSION_COLLISION"
        assert "GET" in methods
        assert remaining == original_remote == first_bytes
        assert hashlib.sha256(remaining).hexdigest() == first_sha
        assert hashlib.sha256(remaining).hexdigest() != second_sha
        assert [item.name for item in client.list_versions()] == [
            FIXED_REMOTE_NAME
        ]
        evidence = {
            "test": "r3_same_length_different_package",
            "name": uploaded.name,
            "first_sha256": first_sha,
            "second_sha256": second_sha,
            "same_length": len(first_bytes),
            "error_code": caught.value.code,
            "methods": methods,
            "remote_unchanged_sha256": hashlib.sha256(remaining).hexdigest(),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))


def test_r3_missing_length_is_unverified_not_content_proof(
    tmp_path, monkeypatch
):
    original_head = webdav_support.WebdavHandler.do_HEAD
    original_propfind = webdav_support.WebdavHandler.do_PROPFIND

    def no_length_head(handler):
        if handler.path.endswith(".kgmbackup"):
            handler.state.record("HEAD", handler.path, handler.headers)
            handler.send_response(200)
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.close_connection = True
            return
        return original_head(handler)

    def no_length_propfind(handler):
        if (
            handler.path.endswith(".kgmbackup")
            and (handler.headers.get("Depth") or "").strip() == "0"
        ):
            handler.state.record("PROPFIND", handler.path, handler.headers)
            handler._send(405)
            return
        return original_propfind(handler)

    monkeypatch.setattr(
        webdav_support.WebdavHandler, "do_HEAD", no_length_head
    )
    monkeypatch.setattr(
        webdav_support.WebdavHandler, "do_PROPFIND", no_length_propfind
    )
    with webdav_support.running_server(tmp_path) as (state, cert, port):
        client = webdav_support.make_client(state, cert, port)
        package = _fixed_package(tmp_path / "fixed-r3-nolen.kgmbackup")
        package_bytes = package.read_bytes()
        package_sha = hashlib.sha256(package_bytes).hexdigest()
        result = client.upload(
            package,
            FIXED_SNAPSHOT_ID,
            created_at=FIXED_CREATED_AT,
        )
        methods = [request["method"] for request in state.requests]
        remote = state.root / "dav" / FIXED_REMOTE_NAME
        remote_bytes = remote.read_bytes()
        assert result.name == FIXED_REMOTE_NAME
        assert result.verified is False
        assert result.already_published is False
        assert "GET" not in methods
        assert "HEAD" in methods and "PROPFIND" in methods
        assert remote_bytes == package_bytes
        assert hashlib.sha256(remote_bytes).hexdigest() == package_sha
        evidence = {
            "test": "r3_missing_length",
            "name": result.name,
            "package_sha256": package_sha,
            "package_size": len(package_bytes),
            "remote_sha256": hashlib.sha256(remote_bytes).hexdigest(),
            "methods": methods,
            "verified": result.verified,
            "proof_kind": getattr(result, "proof_kind", None),
            "proof_remote_sha256": getattr(result, "remote_sha256", None),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))
        assert getattr(result, "proof_kind", None) == "none", evidence
        assert getattr(result, "remote_sha256", None) is None


class _Hooks(MaintenanceHooks):
    def wait_host_idle(self, cancel):
        return not cancel.is_set()

    def stop_transport(self):
        return True


class _EndpointStore:
    def __init__(self, endpoint: WebdavEndpoint):
        self._endpoint = endpoint

    def load(self):
        return self._endpoint

    def status(self):
        return {
            "configured": True,
            "url": self._endpoint.url,
            "username": self._endpoint.username,
            "password_available": True,
        }

    def save(self, *, url, username, password):
        self._endpoint = WebdavEndpoint(
            url=url, username=username, password=password
        )
        return self.status()


def _wd0_host(
    runtime: LocalRuntime,
    endpoint: WebdavEndpoint,
    state,
    cert: Path,
    port: int,
    *,
    credential_root: Path,
) -> mh.MaintenanceHost:
    def client_factory(actual: WebdavEndpoint):
        assert actual.url == endpoint.url
        assert actual.username == endpoint.username
        return webdav_support.make_client(state, cert, port)

    return mh.MaintenanceHost(
        backup_service=SnapshotService(
            runtime,
            app_version=fx.APP_VERSION,
            source_identity=dict(fx.SOURCE_IDENTITY),
        ),
        restore_core=RestoreCore(
            runtime,
            app_version=fx.APP_VERSION,
            source_identity=dict(fx.SOURCE_IDENTITY),
        ),
        hooks=_Hooks(),
        webdav_store=_EndpointStore(endpoint),
        webdav_client_factory=client_factory,
        webdav_work_root=credential_root.parent / "webdav-work",
        schedule_store=backup_chain.ScheduleStore(credential_root),
    )


def _verified_package_identity(service, package: Path):
    verified = service.verify(
        package,
        password=None,
        cancel=threading.Event(),
    )
    try:
        connection = sqlite3.connect(str(verified.database_path))
        try:
            profile = connection.execute(
                "SELECT display_name FROM local_profile"
            ).fetchone()
            pref = connection.execute(
                "SELECT auto_save_minutes FROM local_desktop_preferences"
            ).fetchone()
        finally:
            connection.close()
        return {
            "snapshot_id": verified.manifest["snapshot_id"],
            "format_version": verified.manifest["format_version"],
            "profile": profile[0] if profile is not None else None,
            "auto_save_minutes": pref[0] if pref is not None else None,
            "package_sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
            "package_bytes": package.stat().st_size,
        }
    finally:
        service.discard_verified(verified)


def test_wd0_order_fixture_gated_list_and_catch_up_publish(tmp_path, monkeypatch):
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
        p0_local_bytes = p0.path.read_bytes()
        p1_local_bytes = p1.path.read_bytes()
        p0_local_sha = hashlib.sha256(p0_local_bytes).hexdigest()
        p1_local_sha = hashlib.sha256(p1_local_bytes).hexdigest()
        fx.set_auto_save_preference(runtime_a, 15)

        run_root = tmp_path / "dav-run"
        run_root.mkdir()
        with webdav_support.running_server(run_root) as (state, cert, port):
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
            assert up0.name.startswith("kgm-backup-20261225T080000Z-")
            assert up1.name.startswith("kgm-backup-20261226T080000Z-")
            p0_bytes = (state.root / "dav" / up0.name).read_bytes()
            p1_bytes = (state.root / "dav" / up1.name).read_bytes()
            assert p0_bytes == p0_local_bytes
            assert p1_bytes == p1_local_bytes
            assert [r["method"] for r in state.requests] == [
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
            ]

            credential_root = root_a / "host-cred"
            schedule_store = backup_chain.ScheduleStore(credential_root)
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
            schedule_store.save(schedule)
            host = _wd0_host(
                runtime_a,
                endpoint,
                state,
                cert,
                port,
                credential_root=credential_root,
            )
            # Replace schedule store? _wd0_host already created a fresh one;
            # write the prepared schedule through the host's own store.
            host.schedule_store.save(schedule)
            schedule_record = host.schedule_store.load()
            assert schedule_record.revision == 17
            assert schedule_record.last_success_name == up0.name

            list_started = threading.Event()
            list_release = threading.Event()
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

            def read_stale_list():
                try:
                    list_result["listing"] = host.webdav_list_versions()
                except BaseException as exc:  # noqa: BLE001
                    list_errors.append(exc)

            lister = threading.Thread(target=read_stale_list, daemon=True)
            lister.start()
            assert list_started.wait(10.0)
            requests_during_stale_list = [
                r["method"] for r in state.requests
            ]
            assert requests_during_stale_list == [
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
            ]
            with (
                patch.object(
                    backup_snapshot,
                    "datetime",
                    fx.fixed_datetime(WD0_T2),
                ),
                patch.object(
                    backup_snapshot.uuid,
                    "uuid4",
                    return_value=UUID(hex=WD0_FIXED_IDS[2]),
                ),
            ):
                plan = host._run_schedule_tick(
                    now=datetime.fromisoformat(WD0_SCHEDULE_NOW)
                )
                assert plan is not None and plan["mode"] == "full"
                auto = [
                    op
                    for op in host._ops.values()
                    if op["request_id"].startswith("scheduled-")
                ]
                assert len(auto) == 1
                status = _wait_phase(
                    host, auto[0]["request_id"], {"completed", "error"}
                )
                assert status["phase"] == "completed", status
            p2_files = [
                p
                for p in (state.root / "dav").iterdir()
                if "20261228T000000Z" in p.name
            ]
            assert len(p2_files) == 1
            p2_path = p2_files[0]
            p2_name = p2_path.name
            p2_bytes = p2_path.read_bytes()
            p2_sha = hashlib.sha256(p2_bytes).hexdigest()
            requests_while_p2_done = [r["method"] for r in state.requests]
            assert requests_while_p2_done == [
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
            ]

            list_release.set()
            lister.join(timeout=10.0)
            assert not lister.is_alive()
            assert list_errors == []
            stale_names = [
                item["name"] for item in list_result["listing"]["versions"]
            ]
            fresh = host.webdav_list_versions()
            fresh_names = [item["name"] for item in fresh["versions"]]
            assert stale_names == [up1.name, up0.name]
            assert fresh_names == [p2_name, up1.name, up0.name]
            final_requests = [r["method"] for r in state.requests]
            assert final_requests == [
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
                "PROPFIND",
                "PUT",
                "MOVE",
                "HEAD",
                "PROPFIND",
            ]
            assert "GET" not in final_requests
            assert "DELETE" not in final_requests
            assert (state.root / "dav" / up0.name).read_bytes() == p0_bytes
            assert (state.root / "dav" / up1.name).read_bytes() == p1_bytes

            host.retire()
            host = None
            runtime_a.dispose()
            # Cold reopen A and verify original P0/P1 and newest P2 contents.
            reopened = LocalRuntime(
                root_a / "data", credential_root=root_a / "cred"
            )
            try:
                reopened.prepare()
                reopened_pref = fx.auto_save_preference(reopened)
                assert reopened_pref == 15
                service = SnapshotService(
                    reopened,
                    app_version=fx.APP_VERSION,
                    source_identity=dict(fx.SOURCE_IDENTITY),
                )
                p0_identity = _verified_package_identity(service, p0.path)
                p1_identity = _verified_package_identity(service, p1.path)
                p2_identity = _verified_package_identity(service, p2_path)
                assert p0_identity["profile"] == "WD0 教师 A"
                assert p0_identity["auto_save_minutes"] == 5
                assert p0_identity["snapshot_id"] == WD0_FIXED_IDS[0]
                assert p1_identity["profile"] == "WD0 教师 B"
                assert p1_identity["auto_save_minutes"] == 10
                assert p1_identity["snapshot_id"] == WD0_FIXED_IDS[1]
                assert p2_identity["profile"] == "WD0 教师 A"
                assert p2_identity["auto_save_minutes"] == 15
                assert p2_identity["snapshot_id"] == WD0_FIXED_IDS[2]
                assert p2_identity["format_version"] == 1
                assert p2_identity["auto_save_minutes"] != p1_identity[
                    "auto_save_minutes"
                ]
                assert p2_identity["profile"] != p1_identity["profile"]
                assert p0_identity["package_sha256"] == p0_local_sha
                assert p1_identity["package_sha256"] == p1_local_sha
                assert p2_identity["package_sha256"] == p2_sha
                assert p0.path.read_bytes() == p0_local_bytes
                assert p1.path.read_bytes() == p1_local_bytes
                assert (state.root / "dav" / up0.name).read_bytes() == p0_bytes
                assert (state.root / "dav" / up1.name).read_bytes() == p1_bytes
                assert p2_identity["package_bytes"] == len(p2_bytes)
                evidence = {
                    "test": "wd0_order_fixture",
                    "plan": plan,
                    "stale_list": stale_names,
                    "fresh_list": fresh_names,
                    "requests_final": final_requests,
                    "p0_sha256": p0_local_sha,
                    "p1_sha256": p1_local_sha,
                    "p2_name": p2_name,
                    "p2_sha256": p2_sha,
                    "p0_identity": p0_identity,
                    "p1_identity": p1_identity,
                    "p2_identity": p2_identity,
                    "cold_reopen_auto_save_minutes": reopened_pref,
                }
                print(
                    "WD1_EVIDENCE "
                    + json.dumps(evidence, ensure_ascii=False)
                )
            finally:
                reopened.dispose()
    finally:
        if host is not None:
            host.retire()
        runtime_a.dispose()
        runtime_b.dispose()
