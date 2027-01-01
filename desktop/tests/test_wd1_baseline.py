"""WD1 G2 batch 01 baseline regressions (desktop side), adapted to WD3.

R2: scheduled revision 17 settles exactly once for immediate worker completion
and the marked-first control, using an upload receipt whose immutable name is
derived from the real snapshot creation time; a wrong-name receipt remains a
negative case and never settles plan success.
R3: real loopback WebDAV upload evidence requires the post-MOVE streaming GET
of the final package with SHA-256 confirmation.  The pre-PUT absent probe is a
404 GET; a repeated identical package only rereads the final object, a
same-length different package stays a collision, a missing HEAD length is
verified by the full GET, and a truncated GET has no content proof.
WD0: deterministic two-root order fixture with real snapshots, post-MOVE GET
proofs, and a gated Depth-1 list response while reconnect must issue zero full
package GETs and zero publish writes.

No external network, real credentials or DPAPI is used.
"""

from __future__ import annotations

import hashlib
import http.client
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
import webdav_backup as wb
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


def _record_http_responses(monkeypatch):
    """Record each synthetic server response (method, path, final status)."""
    responses = []
    lock = threading.Lock()
    original_send = webdav_support.WebdavHandler.send_response

    def recording_send(handler, code, *args, **kwargs):
        with lock:
            responses.append(
                {
                    "method": getattr(handler, "command", None),
                    "path": getattr(handler, "path", ""),
                    "status": int(code),
                }
            )
        return original_send(handler, code, *args, **kwargs)

    monkeypatch.setattr(
        webdav_support.WebdavHandler, "send_response", recording_send
    )
    return responses


_EXPECTED_R2_NAME = (
    "kgm-backup-20261231T120000Z-" + "c" * 32 + ".kgmbackup"
)


class _TimedFakeWebdavClient(host_support.FakeWebdavClient):
    """Fake host transport deriving its receipt name from created_at."""

    def __init__(self, endpoint=None, *, report_wrong_name=False):
        super().__init__(endpoint or host_support.FakeWebdavEndpoint())
        self.report_wrong_name = report_wrong_name

    def upload(
        self, path, snapshot_id, *, created_at=None, cancel=None, progress=None
    ):
        if self.upload_error is not None:
            raise self.upload_error
        path = Path(path)
        data = path.read_bytes()
        if progress is not None:
            progress(
                {
                    "stage": "upload",
                    "done": len(data),
                    "total": len(data),
                    "message": "上传备份",
                }
            )
        if self.report_wrong_name:
            name = (
                "kgm-backup-20261119T120000Z-"
                + snapshot_id
                + ".kgmbackup"
            )
        else:
            name = wb.remote_name_for(
                snapshot_id, now=wb._coerce_utc(created_at)
            )
        self.uploads.append(
            {
                "path": path,
                "snapshot_id": snapshot_id,
                "created_at": created_at,
                "bytes": data,
                "name": name,
            }
        )
        if not any(item.name == name for item in self.versions):
            self.versions.append(
                wb.WebdavVersion(
                    name=name, size=len(data), modified_at=None
                )
            )
        digest = hashlib.sha256(data).hexdigest()
        return host_support.FakeUpload(
            name=name,
            size=len(data),
            proof_kind="sha256",
            remote_sha256=digest,
            remote_size=len(data),
            proof_name=name,
        )


def _host_with_schedule(tmp_path, *, client=None, backup=None):
    if client is None:
        client = _TimedFakeWebdavClient()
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
    # The check is bound to the current schedule revision once the schedule
    # store exists; prime it for this legacy R2 fixture.
    host.webdav_list_versions()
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
        assert client.uploads[0]["name"] == _EXPECTED_R2_NAME
        assert client.uploads[0]["created_at"] == "2026-12-31T12:00:00+00:00"
        assert settlements == [17], (
            "expected exactly one scheduled success settlement with revision 17",
            settlements,
        )
        loaded = schedule_store.load()
        assert loaded.last_success_name == _EXPECTED_R2_NAME, (
            "immediate worker completion lost the scheduled success callback",
            loaded.as_public(),
        )
        assert loaded.last_success_destination == "webdav"
        assert loaded.last_success_at is not None
        assert loaded.failure_count == 0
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
        assert loaded.last_success_name == _EXPECTED_R2_NAME
        assert loaded.last_success_at is not None
        assert loaded.failure_count == 0
        assert len(client.uploads) == 1
        assert client.uploads[0]["name"] == _EXPECTED_R2_NAME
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


def test_r2_wrong_remote_name_does_not_settle_revision_17(tmp_path):
    client = _TimedFakeWebdavClient(report_wrong_name=True)
    host, backup, _store, client, schedule_store = _host_with_schedule(
        tmp_path, client=client
    )
    settlements = _capture_scheduled_success(host)
    try:
        schedule = SimpleNamespace(
            encrypted=False, destination="webdav", revision=17
        )
        ref = host._start_scheduled_backup(schedule, {"mode": "full"})
        status = _wait_phase(
            host, ref["request_id"], {"completed", "error", "cancelled"}
        )
        assert status["phase"] in {"completed", "error"}, status
        assert backup.calls == 1
        assert len(client.uploads) == 1
        upload = client.uploads[0]
        wrong_name = (
            "kgm-backup-20261119T120000Z-" + "c" * 32 + ".kgmbackup"
        )
        assert upload["name"] == wrong_name
        assert wrong_name != _EXPECTED_R2_NAME
        # The bytes, length and SHA-256 are genuinely identical; only the
        # immutable remote name does not match the frozen snapshot receipt.
        assert upload["bytes"] == backup.payload
        assert len(upload["bytes"]) == len(backup.payload)
        assert hashlib.sha256(upload["bytes"]).hexdigest() == hashlib.sha256(
            backup.payload
        ).hexdigest()
        assert settlements == [], (
            "wrong remote name must not settle scheduled plan success",
            settlements,
        )
        loaded = schedule_store.load()
        assert loaded.last_success_name is None
        assert loaded.last_success_at is None
        assert loaded.failure_count == 0
        assert loaded.revision == 17
        assert not any(
            str(key).startswith("webdav:")
            for key in host._series_store().load()
        )
        op = host._ops.get(ref["operation_id"])
        assert op is not None
        assert op.get("_schedule_settled") is not True
        print(
            "WD1_EVIDENCE "
            + json.dumps(
                {
                    "test": "r2_wrong_remote_name_negative",
                    "request_id": ref["request_id"],
                    "reported_name": upload["name"],
                    "expected_name": _EXPECTED_R2_NAME,
                    "settlements": settlements,
                    "last_success_name": loaded.last_success_name,
                    "revision": loaded.revision,
                },
                ensure_ascii=False,
            )
        )
    finally:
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


def test_r3_move_reads_final_name_and_confirms_sha256(tmp_path, monkeypatch):
    responses = _record_http_responses(monkeypatch)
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
        assert methods == ["PROPFIND", "GET", "PUT", "MOVE", "GET"]
        assert [entry["method"] for entry in responses] == methods
        assert [entry["status"] for entry in responses] == [
            207,
            404,
            201,
            201,
            200,
        ]
        get_entries = [
            (index, entry)
            for index, entry in enumerate(responses)
            if entry["method"] == "GET"
        ]
        put_index = next(
            index
            for index, entry in enumerate(responses)
            if entry["method"] == "PUT"
        )
        move_index = next(
            index
            for index, entry in enumerate(responses)
            if entry["method"] == "MOVE"
        )
        assert len(get_entries) == 2
        assert [entry["status"] for _index, entry in get_entries] == [404, 200]
        assert all(
            entry["path"].endswith(FIXED_REMOTE_NAME)
            for _index, entry in get_entries
        )
        # The first GET is the absent pre-PUT probe; the second is the real
        # post-MOVE readback of the original final name.
        assert get_entries[0][0] < put_index < move_index < get_entries[1][0]
        assert "HEAD" not in methods
        assert result.name == FIXED_REMOTE_NAME
        assert result.verified is True
        assert result.already_published is False
        assert result.proof_kind == "sha256"
        assert result.remote_sha256 == package_sha
        assert result.remote_size == package_size
        assert result.proof_name == FIXED_REMOTE_NAME
        assert package_size == len(remote_bytes) == result.size
        assert hashlib.sha256(remote_bytes).hexdigest() == package_sha
        evidence = {
            "test": "r3_move_post_get_sha256",
            "name": result.name,
            "package_sha256": package_sha,
            "package_size": package_size,
            "remote_sha256": hashlib.sha256(remote_bytes).hexdigest(),
            "methods": methods,
            "response_statuses": [entry["status"] for entry in responses],
            "verified": result.verified,
            "proof_kind": getattr(result, "proof_kind", None),
            "proof_remote_sha256": getattr(result, "remote_sha256", None),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))


def test_r3_duplicate_same_bytes_rereads_without_reupload(
    tmp_path, monkeypatch
):
    responses = _record_http_responses(monkeypatch)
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
        first_request_count = len(state.requests)
        assert first.name == FIXED_REMOTE_NAME
        assert first.verified is True
        assert first.proof_kind == "sha256"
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
        second_requests = state.requests[first_request_count:]
        second_responses = responses[first_request_count:]
        after = remote.read_bytes()
        assert methods == [
            "PROPFIND",
            "GET",
            "PUT",
            "MOVE",
            "GET",
            "PROPFIND",
            "GET",
        ]
        assert [entry["method"] for entry in responses] == methods
        assert [entry["status"] for entry in responses] == [
            207,
            404,
            201,
            201,
            200,
            207,
            200,
        ]
        # The repeated identical package only issues collection read plus one
        # GET of the final name; zero PUT/MOVE are sent on the second call.
        assert [request["method"] for request in second_requests] == [
            "PROPFIND",
            "GET",
        ]
        assert [entry["status"] for entry in second_responses] == [207, 200]
        assert methods.count("PUT") == 1
        assert methods.count("MOVE") == 1
        assert "DELETE" not in methods
        assert len(get_requests) == 3
        assert all(
            request["path"].endswith(FIXED_REMOTE_NAME)
            for request in get_requests
        )
        assert second.already_published is True
        assert second.name == first.name == FIXED_REMOTE_NAME
        assert after == before
        assert len(after) == len(package_bytes) == second.size
        assert hashlib.sha256(after).hexdigest() == package_sha
        evidence = {
            "test": "r3_duplicate_same_bytes_readback",
            "name": second.name,
            "package_sha256": package_sha,
            "package_size": len(package_bytes),
            "remote_size": len(after),
            "remote_sha256": hashlib.sha256(after).hexdigest(),
            "methods": methods,
            "response_statuses": [entry["status"] for entry in responses],
            "get_count": len(get_requests),
            "second_methods": [
                request["method"] for request in second_requests
            ],
            "already_published": second.already_published,
            "proof_kind": getattr(second, "proof_kind", None),
            "proof_remote_sha256": getattr(second, "remote_sha256", None),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))
        assert second.proof_kind == "sha256", evidence
        assert second.remote_sha256 == package_sha
        assert second.remote_size == len(package_bytes)
        assert second.proof_name == FIXED_REMOTE_NAME


def test_r3_same_length_different_package_is_collision_not_replaced(
    tmp_path, monkeypatch
):
    responses = _record_http_responses(monkeypatch)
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
        first_request_count = len(state.requests)
        remote = state.root / "dav" / uploaded.name
        original_remote = remote.read_bytes()
        assert uploaded.name == FIXED_REMOTE_NAME
        assert uploaded.verified is True
        assert original_remote == first_bytes
        with pytest.raises(wb.WebdavError) as caught:
            client.upload(
                second_pkg,
                FIXED_SNAPSHOT_ID,
                created_at=FIXED_CREATED_AT,
            )
        methods = [request["method"] for request in state.requests]
        second_requests = state.requests[first_request_count:]
        remaining = remote.read_bytes()
        assert caught.value.code == "WEBDAV_VERSION_COLLISION"
        assert methods == [
            "PROPFIND",
            "GET",
            "PUT",
            "MOVE",
            "GET",
            "PROPFIND",
            "GET",
        ]
        assert [entry["status"] for entry in responses] == [
            207,
            404,
            201,
            201,
            200,
            207,
            200,
        ]
        # The conflicting second upload detects the different same-length
        # bytes by GET and stops before any new PUT or MOVE.
        assert [request["method"] for request in second_requests] == [
            "PROPFIND",
            "GET",
        ]
        assert methods.count("PUT") == 1
        assert methods.count("MOVE") == 1
        assert "DELETE" not in methods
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
            "second_methods": [
                request["method"] for request in second_requests
            ],
            "remote_unchanged_sha256": hashlib.sha256(remaining).hexdigest(),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))


def test_r3_missing_head_length_full_get_verifies_sha256(
    tmp_path, monkeypatch
):
    responses = _record_http_responses(monkeypatch)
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
        assert methods == ["PROPFIND", "GET", "PUT", "MOVE", "GET"]
        assert [entry["method"] for entry in responses] == methods
        assert [entry["status"] for entry in responses] == [
            207,
            404,
            201,
            201,
            200,
        ]
        assert responses[-1]["method"] == "GET"
        assert responses[-1]["status"] == 200
        assert responses[-1]["path"].endswith(FIXED_REMOTE_NAME)
        assert "HEAD" not in methods
        assert result.name == FIXED_REMOTE_NAME
        assert result.verified is True
        assert result.already_published is False
        assert result.proof_kind == "sha256"
        assert result.remote_sha256 == package_sha
        assert result.remote_size == len(package_bytes)
        assert result.proof_name == FIXED_REMOTE_NAME
        assert remote_bytes == package_bytes
        assert hashlib.sha256(remote_bytes).hexdigest() == package_sha
        evidence = {
            "test": "r3_missing_head_length_full_get_sha256",
            "name": result.name,
            "package_sha256": package_sha,
            "package_size": len(package_bytes),
            "remote_sha256": hashlib.sha256(remote_bytes).hexdigest(),
            "methods": methods,
            "response_statuses": [entry["status"] for entry in responses],
            "verified": result.verified,
            "proof_kind": getattr(result, "proof_kind", None),
            "proof_remote_sha256": getattr(result, "remote_sha256", None),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))


def test_r3_truncated_get_is_rejected_without_content_proof(
    tmp_path, monkeypatch
):
    responses = _record_http_responses(monkeypatch)
    with webdav_support.running_server(tmp_path) as (state, cert, port):
        client = webdav_support.make_client(state, cert, port)
        package = _fixed_package(tmp_path / "fixed-r3-truncated.kgmbackup")
        package_bytes = package.read_bytes()
        package_sha = hashlib.sha256(package_bytes).hexdigest()
        state.truncate_download = True
        with pytest.raises(wb.WebdavError) as caught:
            client.upload(
                package,
                FIXED_SNAPSHOT_ID,
                created_at=FIXED_CREATED_AT,
            )
        methods = [request["method"] for request in state.requests]
        remote = state.root / "dav" / FIXED_REMOTE_NAME
        remote_bytes = remote.read_bytes()
        assert caught.value.code == "WEBDAV_VERIFY_FAILED"
        assert methods == ["PROPFIND", "GET", "PUT", "MOVE", "GET"]
        assert [entry["method"] for entry in responses] == methods
        assert [entry["status"] for entry in responses] == [
            207,
            404,
            201,
            201,
            200,
        ]
        assert methods.count("PUT") == 1
        assert methods.count("MOVE") == 1
        assert remote_bytes == package_bytes
        assert hashlib.sha256(remote_bytes).hexdigest() == package_sha
        evidence = {
            "test": "r3_truncated_get_rejected",
            "name": FIXED_REMOTE_NAME,
            "package_sha256": package_sha,
            "package_size": len(package_bytes),
            "remote_sha256": hashlib.sha256(remote_bytes).hexdigest(),
            "methods": methods,
            "response_statuses": [entry["status"] for entry in responses],
            "error_code": caught.value.code,
            "verified": False,
            "proof_kind": None,
            "proof_remote_sha256": None,
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))


def test_r3_large_package_get_is_streamed_and_sha256_verified(
    tmp_path, monkeypatch
):
    responses = _record_http_responses(monkeypatch)
    snapshot_id = "000000000000000000000000000000d5"
    expected_name = wb.remote_name_for(
        snapshot_id, now=FIXED_CREATED_AT
    )
    payload = (
        b"WD1-R3-LARGE-PACKAGE-STREAM-0123456789" * 4000
    )
    with webdav_support.running_server(tmp_path) as (state, cert, port):
        client = webdav_support.make_client(
            state, cert, port, chunk_bytes=8192
        )
        assert client.chunk_bytes == 8192
        package = tmp_path / "fixed-r3-large.kgmbackup"
        webdav_support.build_password_package(package, payload=payload)
        package_bytes = package.read_bytes()
        package_sha = hashlib.sha256(package_bytes).hexdigest()
        assert len(package_bytes) > client.chunk_bytes * 10
        observed_chunks = []
        original_read = http.client.HTTPResponse.read

        def observed_read(response, amt=None):
            chunk = original_read(response, amt)
            if (
                response.status == 200
                and amt == client.chunk_bytes
                and chunk
            ):
                observed_chunks.append(len(chunk))
            return chunk

        monkeypatch.setattr(
            http.client.HTTPResponse, "read", observed_read
        )
        result = client.upload(
            package,
            snapshot_id,
            created_at=FIXED_CREATED_AT,
        )
        methods = [request["method"] for request in state.requests]
        remote = state.root / "dav" / expected_name
        remote_bytes = remote.read_bytes()
        assert methods == ["PROPFIND", "GET", "PUT", "MOVE", "GET"]
        assert [entry["method"] for entry in responses] == methods
        assert [entry["status"] for entry in responses] == [
            207,
            404,
            201,
            201,
            200,
        ]
        assert result.name == expected_name
        assert result.verified is True
        assert result.already_published is False
        assert result.proof_kind == "sha256"
        assert result.remote_sha256 == package_sha
        assert result.remote_size == len(package_bytes) == result.size
        assert result.proof_name == expected_name
        assert remote_bytes == package_bytes
        assert hashlib.sha256(remote_bytes).hexdigest() == package_sha
        # The post-MOVE GET was consumed in bounded chunks, not one whole
        # in-memory read or a HEAD-only length check.
        assert len(observed_chunks) > 1
        assert sum(observed_chunks) == len(package_bytes)
        assert all(
            0 < size <= client.chunk_bytes for size in observed_chunks
        )
        evidence = {
            "test": "r3_large_package_stream_sha256",
            "name": result.name,
            "package_sha256": package_sha,
            "package_size": len(package_bytes),
            "remote_sha256": hashlib.sha256(remote_bytes).hexdigest(),
            "methods": methods,
            "response_statuses": [entry["status"] for entry in responses],
            "chunk_bytes": client.chunk_bytes,
            "stream_read_count": len(observed_chunks),
            "stream_bytes": sum(observed_chunks),
            "verified": result.verified,
            "proof_kind": getattr(result, "proof_kind", None),
            "proof_remote_sha256": getattr(result, "remote_sha256", None),
        }
        print("WD1_EVIDENCE " + json.dumps(evidence, ensure_ascii=False))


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
            response_log = []
            response_lock = threading.Lock()
            list_started = threading.Event()
            list_release = threading.Event()
            gate = {"armed": False}
            original_send = webdav_support.WebdavHandler.send_response

            def gated_send(handler, code, *args, **kwargs):
                with response_lock:
                    response_log.append(
                        {
                            "method": getattr(handler, "command", None),
                            "path": getattr(handler, "path", ""),
                            "status": int(code),
                        }
                    )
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
            assert hashlib.sha256(p0_bytes).hexdigest() == p0_local_sha
            assert hashlib.sha256(p1_bytes).hexdigest() == p1_local_sha
            assert up0.verified is True and up1.verified is True
            assert up0.proof_kind == "sha256" and up1.proof_kind == "sha256"
            assert up0.proof_name == up0.name
            assert up1.proof_name == up1.name
            assert up0.remote_sha256 == p0_local_sha
            assert up1.remote_sha256 == p1_local_sha
            assert up0.remote_size == len(p0_local_bytes)
            assert up1.remote_size == len(p1_local_bytes)
            assert up0.already_published is False
            assert up1.already_published is False
            initial_methods = [r["method"] for r in state.requests]
            assert initial_methods == [
                "PROPFIND",
                "GET",
                "PUT",
                "MOVE",
                "GET",
                "PROPFIND",
                "GET",
                "PUT",
                "MOVE",
                "GET",
            ]
            assert [entry["method"] for entry in response_log] == initial_methods
            assert [entry["status"] for entry in response_log] == [
                207,
                404,
                201,
                201,
                200,
                207,
                404,
                201,
                201,
                200,
            ]
            initial_get_paths = [
                entry["path"]
                for entry in response_log
                if entry["method"] == "GET"
            ]
            assert initial_get_paths == [
                "/dav/" + up0.name,
                "/dav/" + up0.name,
                "/dav/" + up1.name,
                "/dav/" + up1.name,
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

            list_result = {}
            list_errors = []

            def read_stale_list():
                try:
                    list_result["listing"] = host.webdav_list_versions()
                except BaseException as exc:  # noqa: BLE001
                    list_errors.append(exc)

            initial_request_count = len(state.requests)
            gate["armed"] = True
            lister = threading.Thread(target=read_stale_list, daemon=True)
            lister.start()
            assert list_started.wait(10.0)
            requests_during_stale_list = [
                r["method"] for r in state.requests
            ]
            assert requests_during_stale_list == initial_methods + [
                "PROPFIND"
            ]
            held_requests = state.requests[initial_request_count:]
            assert len(held_requests) == 1
            assert held_requests[0]["method"] == "PROPFIND"
            assert held_requests[0]["path"] == "/dav/"
            assert not [
                request
                for request in held_requests
                if request["method"] == "GET"
                and request["path"].split("?", 1)[0].endswith(".kgmbackup")
            ]
            assert not [
                request
                for request in held_requests
                if request["method"]
                in {"PUT", "MOVE", "MKCOL", "DELETE"}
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
                # WD2: the held read-only list is a pending check; the due
                # schedule tick must refuse to publish before the list answer.
                plan = host._run_schedule_tick(
                    now=datetime.fromisoformat(WD0_SCHEDULE_NOW)
                )
                assert plan is None
                auto = [
                    op
                    for op in host._ops.values()
                    if op["request_id"].startswith("scheduled-")
                ]
                assert auto == []
            requests_while_held = [r["method"] for r in state.requests]
            assert requests_while_held == initial_methods + [
                "PROPFIND"
            ]
            assert len(state.requests) == initial_request_count + 1
            held_requests_after_tick = state.requests[initial_request_count:]
            held_full_package_gets = [
                request
                for request in held_requests_after_tick
                if request["method"] == "GET"
                and request["path"].split("?", 1)[0].endswith(".kgmbackup")
            ]
            held_publish_writes = [
                request
                for request in held_requests_after_tick
                if request["method"]
                in {"PUT", "MOVE", "MKCOL", "DELETE"}
            ]
            assert held_full_package_gets == []
            assert held_publish_writes == []
            assert not any(
                "20261228T000000Z" in p.name
                for p in (state.root / "dav").iterdir()
            )
            unchanged_schedule = host.schedule_store.load()
            assert unchanged_schedule.revision == 17
            assert unchanged_schedule.last_success_name == up0.name
            assert unchanged_schedule.failure_count == 0

            list_release.set()
            lister.join(timeout=10.0)
            assert not lister.is_alive()
            assert list_errors == []
            stale_names = [
                item["name"] for item in list_result["listing"]["versions"]
            ]
            assert stale_names == [up1.name, up0.name]
            check_status = host.webdav_check_status()
            assert check_status["state"] == "blocked"
            assert check_status["classification"] == "needs_wd3"
            # Default production relation is unknown: even after the list is
            # released the due tick is refused, with no P2 package or write.
            assert (
                host._run_schedule_tick(
                    now=datetime.fromisoformat(WD0_SCHEDULE_NOW)
                )
                is None
            )
            fresh = host.webdav_list_versions()
            fresh_names = [item["name"] for item in fresh["versions"]]
            assert fresh_names == [up1.name, up0.name]
            final_requests = [r["method"] for r in state.requests]
            assert final_requests == initial_methods + [
                "PROPFIND",
                "PROPFIND",
            ]
            assert [entry["method"] for entry in response_log] == final_requests
            assert [entry["status"] for entry in response_log] == [
                207,
                404,
                201,
                201,
                200,
                207,
                404,
                201,
                201,
                200,
                207,
                207,
            ]
            reconnect_requests = state.requests[initial_request_count:]
            assert all(
                request["method"] == "PROPFIND"
                for request in reconnect_requests
            )
            # Zero whole-package GET and zero publish writes throughout the
            # held reconnect list and after its release/recheck.
            reconnect_full_package_gets = [
                request
                for request in reconnect_requests
                if request["method"] == "GET"
                and request["path"].split("?", 1)[0].endswith(".kgmbackup")
            ]
            reconnect_publish_writes = [
                request
                for request in reconnect_requests
                if request["method"]
                in {"PUT", "MOVE", "MKCOL", "DELETE"}
            ]
            assert reconnect_full_package_gets == []
            assert reconnect_publish_writes == []
            assert "HEAD" not in final_requests
            assert "DELETE" not in final_requests
            assert not any(
                "20261228T000000Z" in p.name
                for p in (state.root / "dav").iterdir()
            )
            assert sorted(
                p.name for p in (state.root / "dav").iterdir()
            ) == sorted([up0.name, up1.name])
            assert (state.root / "dav" / up0.name).read_bytes() == p0_bytes
            assert (state.root / "dav" / up1.name).read_bytes() == p1_bytes

            host.retire()
            host = None
            runtime_a.dispose()
            # Cold reopen A and verify original P0/P1 contents; the WD2 gate
            # refused the old-point P2 publication instead of preempting P1.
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
                assert p0_identity["profile"] == "WD0 教师 A"
                assert p0_identity["auto_save_minutes"] == 5
                assert p0_identity["snapshot_id"] == WD0_FIXED_IDS[0]
                assert p1_identity["profile"] == "WD0 教师 B"
                assert p1_identity["auto_save_minutes"] == 10
                assert p1_identity["snapshot_id"] == WD0_FIXED_IDS[1]
                assert p1_identity["format_version"] == 1
                assert p0_identity["package_sha256"] == p0_local_sha
                assert p1_identity["package_sha256"] == p1_local_sha
                assert p0.path.read_bytes() == p0_local_bytes
                assert p1.path.read_bytes() == p1_local_bytes
                assert (state.root / "dav" / up0.name).read_bytes() == p0_bytes
                assert (state.root / "dav" / up1.name).read_bytes() == p1_bytes
                evidence = {
                    "test": "wd2_wd0_gate_refusal",
                    "plan": plan,
                    "stale_list": stale_names,
                    "fresh_list": fresh_names,
                    "initial_methods": initial_methods,
                    "initial_response_statuses": [
                        entry["status"] for entry in response_log[:10]
                    ],
                    "initial_package_sha256": {
                        "p0": up0.remote_sha256,
                        "p1": up1.remote_sha256,
                    },
                    "held_requests": [
                        request["method"]
                        for request in held_requests_after_tick
                    ],
                    "held_full_package_gets": len(held_full_package_gets),
                    "held_publish_writes": len(held_publish_writes),
                    "requests_final": final_requests,
                    "reconnect_full_package_gets": len(
                        reconnect_full_package_gets
                    ),
                    "reconnect_publish_writes": len(reconnect_publish_writes),
                    "p0_sha256": p0_local_sha,
                    "p1_sha256": p1_local_sha,
                    "check_status": check_status,
                    "p0_identity": p0_identity,
                    "p1_identity": p1_identity,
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
