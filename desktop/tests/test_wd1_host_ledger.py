"""WD1 batch 05 host ledger regressions (synthetic, no external effects)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import backup_chain as bc
import continuity_store as cs
import maintenance_host as mh
import webdav_backup as wb
import webdav_credentials as wc
from app.local import credentials

LINEAGE = "f" * 32


def _safe_webdav_relation(_context):
    return {"verdict": "safe_same_source", "reason": "wd1-fixture-explicit"}


@pytest.fixture()
def memory_dpapi(monkeypatch):
    vault: dict[bytes, bytes] = {}

    def protect(plaintext: bytes, *_args, **_kwargs) -> bytes:
        token = b"wd1-05-dpapi-" + __import__("os").urandom(24)
        vault[token] = bytes(plaintext)
        return token

    def unprotect(token: bytes, *_args, **_kwargs) -> bytes:
        return vault[bytes(token)]

    monkeypatch.setattr(credentials, "_dpapi_protect", protect)
    monkeypatch.setattr(credentials, "_dpapi_unprotect", unprotect)
    return vault


def _archive(tmp_path: Path, *, n: int = 7, lineage: str = LINEAGE):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "archive.db"
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS local_continuity_state "
            "(lineage_id TEXT NOT NULL, change_seq INTEGER NOT NULL)"
        )
        connection.execute("DELETE FROM local_continuity_state")
        connection.execute(
            "INSERT INTO local_continuity_state VALUES (?, ?)",
            (lineage, n),
        )
        connection.commit()
    finally:
        connection.close()
    runtime = SimpleNamespace(
        db_path=db_path, credential_root=tmp_path / "cred"
    )
    return db_path, runtime


def _set_n(db_path: Path, n: int) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute(
            "UPDATE local_continuity_state SET change_seq=?", (n,)
        )
        connection.commit()
    finally:
        connection.close()


class _Cancelled(Exception):
    code = "LOCAL_BACKUP_CANCELLED"


class FakePackageBackup:
    def __init__(self, runtime, *, n: int = 7, lineage: str = LINEAGE):
        self.runtime = runtime
        self.n = n
        self.lineage = lineage
        self.calls = 0
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()
        self.cancel_calls = 0
        self.error: BaseException | None = None

    def create(
        self,
        target,
        *,
        password,
        cancel,
        progress=None,
        ai_portable=None,
    ):
        self.entered.set()
        self.gate.wait(10.0)
        if cancel.is_set():
            self.cancel_calls += 1
            raise _Cancelled("canceled")
        if self.error is not None:
            raise self.error
        self.calls += 1
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = f"synthetic-package-{self.calls}-{self.n}".encode("utf-8")
        path.write_bytes(data)
        snapshot_id = f"{self.calls:032x}"
        if progress is not None:
            progress({"stage": "verify", "done": 1, "total": 1})
        return SimpleNamespace(
            path=path,
            snapshot_id=snapshot_id,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            verified=True,
            manifest={"created_at": "2026-12-31T12:00:00Z"},
            continuity=SimpleNamespace(
                lineage_id=self.lineage, change_seq=self.n
            ),
        )


class FakeRemoteClient:
    def __init__(self, endpoint, *, proof_kind="sha256"):
        self.endpoint = endpoint
        self.proof_kind = proof_kind
        self.ensure_calls = 0
        self.uploads: list[dict] = []
        self.gets = 0
        self.upload_error = None
        self.upload_gate: threading.Event | None = None
        self.upload_gates: list[threading.Event] = []
        self.upload_entered = threading.Event()
        self.ensure_gate: threading.Event | None = None
        self.ensure_entered = threading.Event()
        self.ensure_error = None
        self.download_gate: threading.Event | None = None
        self.download_entered = threading.Event()
        self.downloads: list[dict] = []
        self.download_bytes = b"synthetic-downloaded-package"
        self.versions: list = []

    def ensure_collection(self, *, timeout=None):
        self.ensure_calls += 1
        self.ensure_entered.set()
        if self.ensure_gate is not None:
            assert self.ensure_gate.wait(10.0)
        if self.ensure_error is not None:
            raise self.ensure_error
        return {"ok": True, "created": False}

    def list_versions(self):
        return list(self.versions)

    def upload(
        self,
        package_path,
        snapshot_id,
        *,
        created_at=None,
        cancel=None,
        progress=None,
    ):
        self.upload_entered.set()
        gate = self.upload_gates.pop(0) if self.upload_gates else self.upload_gate
        if gate is not None:
            assert gate.wait(10.0)
        if self.upload_error is not None:
            raise self.upload_error
        path = Path(package_path)
        data = path.read_bytes()
        name = wb.remote_name_for(
            snapshot_id, now=wb._coerce_utc(created_at)
        )
        self.uploads.append(
            {
                "name": name,
                "snapshot_id": snapshot_id,
                "bytes": data,
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
        if not any(item.name == name for item in self.versions):
            self.versions.append(
                wb.WebdavVersion(
                    name=name, size=len(data), modified_at=None
                )
            )
        if progress is not None:
            progress({"stage": "upload", "done": len(data), "total": len(data)})
        if self.proof_kind == "sha256":
            return wb.UploadResult(
                name=name,
                size=len(data),
                already_published=False,
                verified=True,
                proof_kind="sha256",
                remote_sha256=hashlib.sha256(data).hexdigest(),
                remote_size=len(data),
                proof_name=name,
            )
        if self.proof_kind == "size_only":
            return wb.UploadResult(
                name=name,
                size=len(data),
                already_published=False,
                verified=True,
                proof_kind="size_only",
                remote_sha256=None,
                remote_size=len(data),
                proof_name=name,
            )
        return wb.UploadResult(
            name=name,
            size=len(data),
            already_published=False,
            verified=False,
            proof_kind="none",
            remote_sha256=None,
            remote_size=None,
            proof_name=name,
        )

    def download(self, name, destination, *, fd=None, progress=None, cancel=None):
        self.download_entered.set()
        if self.download_gate is not None:
            assert self.download_gate.wait(10.0)
        if cancel is not None and cancel.is_set():
            if fd is not None:
                os.close(fd)
            raise wb.WebdavCancelled()
        self.downloads.append({"name": name, "destination": Path(destination)})
        data = self.download_bytes
        if fd is not None:
            with os.fdopen(fd, "wb") as sink:
                sink.write(data)
                sink.flush()
        else:
            Path(destination).write_bytes(data)
        return SimpleNamespace(
            name=name,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            encrypted=True,
        )


class FakeCore:
    def __init__(self, runtime=None):
        self.runtime = runtime

    def recover(self):
        return {"state": "none"}


def _wait_phase(host, request_id, phases, timeout=10.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            last = result["status"]
            if last["phase"] in phases:
                return last
        time.sleep(0.01)
    raise AssertionError(f"phase {phases} not reached: {last}")


def _wait_until(predicate, timeout=10.0, label="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError(f"{label} not reached")


def _scheduled_ops(host):
    with host._lock:
        return [op for op in host._ops.values() if op.get("_scheduled")]


def _host(
    tmp_path,
    *,
    n=7,
    proof_kind="sha256",
    schedule=None,
    lineage=LINEAGE,
):
    db_path, runtime = _archive(tmp_path, n=n, lineage=lineage)
    backup = FakePackageBackup(runtime, n=n, lineage=lineage)
    cred_root = tmp_path / "cred"
    store = wc.WebdavCredentialStore(cred_root)
    store.save(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    endpoint = store.load()
    client = FakeRemoteClient(endpoint, proof_kind=proof_kind)
    ledger = cs.ContinuityStore(cred_root)
    schedule_store = bc.ScheduleStore(cred_root)
    if schedule is not None:
        schedule_store.save(schedule)
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        schedule_store=schedule_store,
        schedule_secret_store=None,
        continuity_store=ledger,
        webdav_relation_decider=_safe_webdav_relation,
    )
    # Legacy WD1 behaviour tests explicitly inject the trusted relation verdict
    # and prime the safe check; production defaults to unknown/blocked.
    host.webdav_list_versions()
    return SimpleNamespace(
        host=host,
        backup=backup,
        client=client,
        store=store,
        ledger=ledger,
        db_path=db_path,
        runtime=runtime,
        cred_root=cred_root,
        schedule_store=schedule_store,
    )


def test_continuity_store_identity_rotation_integrity_and_config_generation(
    tmp_path, memory_dpapi
):
    cred_root = tmp_path / "cred"
    store = cs.ContinuityStore(cred_root)
    initial = store.load()
    device = initial["device_id"]
    generation = initial["generation"]
    assert len(device) == 32 and len(generation) == 32
    synced = store.sync_archive(LINEAGE, observed_n=7)
    generation = synced["generation"]
    restart = cs.ContinuityStore(cred_root)
    again = restart.sync_archive(LINEAGE, observed_n=8)
    assert again["device_id"] == device
    assert again["generation"] == generation
    changed = restart.sync_archive("e" * 32, observed_n=0)
    assert changed["device_id"] == device
    assert changed["generation"] != generation

    target = cs.target_key(
        "webdav", "https://dav.example/backup/", "teacher"
    )
    store.begin_operation(
        "op-6",
        kind="backup",
        category="webdav",
        target=target,
        config_generation="c1",
        request_id="req-6",
    )
    store.freeze_operation(
        "op-6",
        snapshot_id="a" * 32,
        n=6,
        package_sha256="1" * 64,
        package_size=10,
        target_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
    )
    store.mark_uploading(
        "op-6",
        package_sha256="1" * 64,
        package_size=10,
        target_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
    )
    confirmed = store.record_upload_proof(
        "op-6",
        remote_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
        remote_size=10,
        remote_sha256="1" * 64,
    )
    assert confirmed["state"] == "confirmed"
    assert confirmed["updated_k"] is True
    state = store.load()
    scope = next(iter(state["scopes"].values()))
    stamp = scope["last_confirmed_upload"]["at"]
    duplicate = store.record_upload_proof(
        "op-6",
        remote_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
        remote_size=10,
        remote_sha256="1" * 64,
    )
    assert duplicate["state"] == "confirmed"
    assert duplicate["updated_k"] is False
    assert next(iter(store.load()["scopes"].values()))[
        "last_confirmed_upload"
    ]["at"] == stamp

    # Config generation C changes even when the same values are saved again.
    cred = wc.WebdavCredentialStore(cred_root)
    cred.save(url="https://dav.example/backup/", username="teacher", password="secret")
    first_gen = cred.load().config_generation
    cred.save(url="https://dav.example/backup/", username="teacher", password="secret")
    second_gen = cred.load().config_generation
    assert first_gen and second_gen and first_gen != second_gen

    # Corrupt ledger is detected, never treated as empty success.
    store.path.write_bytes(b"{broken")
    with pytest.raises(cs.ContinuityStoreError) as caught:
        cs.ContinuityStore(cred_root).load()
    assert caught.value.code == "CONTINUITY_LEDGER_CORRUPT"


def test_webdav_k_7_8_size_only_pending_and_corrupt_cold(tmp_path, memory_dpapi):
    ctx = _host(tmp_path, n=6, proof_kind="sha256")
    try:
        # Seed a confirmed point K=6 through the real host path.
        ctx.host.start_webdav_backup(
            request_id="seed-6", password="pw", explicit_plaintext=False
        )
        seed_status = _wait_phase(ctx.host, "seed-6", {"completed", "error"})
        assert seed_status["phase"] == "completed", seed_status["error"]
        status = ctx.host.continuity_status()
        assert status["state"] == "covered", status
        assert status["covered_change_seq"] == 6
        assert status["has_unuploaded_changes"] is False
        seeded_at = status["confirmed_upload_at"]
        assert seeded_at

        # Freeze 7, hold PUT response while local N advances to 8.
        _set_n(ctx.db_path, 7)
        ctx.backup.n = 7
        ctx.client.upload_gate = threading.Event()
        ctx.client.upload_entered.clear()
        ctx.host.start_webdav_backup(
            request_id="seven", password="pw", explicit_plaintext=False
        )
        assert ctx.client.upload_entered.wait(10.0)
        _set_n(ctx.db_path, 8)
        ctx.client.upload_gate.set()
        assert _wait_phase(ctx.host, "seven", {"completed", "error"})[
            "phase"
        ] == "completed"
        status = ctx.host.continuity_status()
        assert status["local_change_seq"] == 8
        assert status["covered_change_seq"] == 7
        assert status["has_unuploaded_changes"] is True
        assert status["confirmed_upload_at"] != seeded_at
        time_k7 = status["confirmed_upload_at"]

        # Confirm snapshot 8 -> K=8; old/duplicate 7 proof cannot regress/time.
        ctx.backup.n = 8
        ctx.client.upload_gate = None
        ctx.host.start_webdav_backup(
            request_id="eight", password="pw", explicit_plaintext=False
        )
        assert _wait_phase(ctx.host, "eight", {"completed", "error"})[
            "phase"
        ] == "completed"
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 8
        assert status["has_unuploaded_changes"] is False
        time_k8 = status["confirmed_upload_at"]
        assert time_k8 != time_k7

        ops = ctx.host._ops
        seven_op = next(
            op for op in ops.values() if op["request_id"] == "seven"
        )
        duplicate = ctx.ledger.record_upload_proof(
            seven_op["operation_id"],
            remote_name=ctx.client.uploads[-2]["name"],
            remote_size=len(ctx.client.uploads[-2]["bytes"]),
            remote_sha256=ctx.client.uploads[-2]["sha256"],
        )
        assert duplicate["state"] == "confirmed"
        assert duplicate["updated_k"] is False
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 8
        assert status["confirmed_upload_at"] == time_k8

        # Normal MOVE with equal length only: verified transport, K pending.
        _set_n(ctx.db_path, 9)
        ctx.backup.n = 9
        ctx.client.proof_kind = "size_only"
        ctx.host.start_webdav_backup(
            request_id="nine-size-only", password="pw", explicit_plaintext=False
        )
        nine_status = _wait_phase(
            ctx.host, "nine-size-only", {"completed", "error"}
        )
        assert nine_status["phase"] == "completed"
        assert "待核对" in nine_status["protection"]["display_text"]
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 8
        assert status["confirmed_upload_at"] == time_k8
        assert status["upload_unknown"] is True
        assert status["has_unuploaded_changes"] is True
        assert status["reasons"] == ["UPLOAD_RESULT_UNKNOWN"]

        # Cold open after corruption: no false coverage and no new upload.
        uploads_before = len(ctx.client.uploads)
        ctx.host.retire()
        ctx.ledger.path.write_bytes(b"corrupt")
        cold = mh.MaintenanceHost(
            backup_service=ctx.backup,
            restore_core=None,
            webdav_store=ctx.store,
            webdav_client_factory=lambda _endpoint: ctx.client,
            webdav_work_root=tmp_path / "webdav-work",
            schedule_store=ctx.schedule_store,
            continuity_store=cs.ContinuityStore(ctx.cred_root),
        )
        try:
            broken = cold.continuity_status()
            assert broken["state"] == "ledger_corrupt", broken
            assert broken["covered_change_seq"] is None
            assert broken["has_unuploaded_changes"] is None
            assert broken["upload_unknown"] is True
            with pytest.raises(mh.MaintenanceHostError) as caught:
                cold.start_webdav_backup(
                    request_id="after-corrupt",
                    password="pw",
                    explicit_plaintext=False,
                )
            assert caught.value.code == "CONTINUITY_LEDGER_CORRUPT"
            assert len(ctx.client.uploads) == uploads_before
        finally:
            cold.retire()
    finally:
        ctx.host.retire()


def test_ledger_intent_freeze_and_unknown_upload_fail_closed(tmp_path, memory_dpapi):
    # Intent failure: zero snapshot/upload.
    ctx = _host(tmp_path / "intent")
    try:
        original_begin = ctx.ledger.begin_operation

        def deny_begin(*_args, **_kwargs):
            raise cs.ContinuityStoreError(
                "CONTINUITY_LEDGER_WRITE_FAILED", "denied"
            )

        ctx.ledger.begin_operation = deny_begin  # type: ignore[method-assign]
        with pytest.raises(mh.MaintenanceHostError) as denied:
            ctx.host.start_webdav_backup(
                request_id="intent-fail",
                password="pw",
                explicit_plaintext=False,
            )
        assert denied.value.code == "CONTINUITY_LEDGER_WRITE_FAILED"
        assert ctx.backup.calls == 0
        assert ctx.client.uploads == []
        ctx.ledger.begin_operation = original_begin  # type: ignore[method-assign]
    finally:
        ctx.host.retire()

    # Freeze write failure: package staged, zero upload.
    ctx = _host(tmp_path / "freeze")
    try:
        ctx.ledger.freeze_operation = lambda *_a, **_k: (_ for _ in ()).throw(  # type: ignore[method-assign]
            cs.ContinuityStoreError("CONTINUITY_LEDGER_WRITE_FAILED", "denied")
        )
        ctx.host.start_webdav_backup(
            request_id="freeze-fail", password="pw", explicit_plaintext=False
        )
        failed = _wait_phase(ctx.host, "freeze-fail", {"error"})
        assert failed["error"]["code"] == "CONTINUITY_LEDGER_WRITE_FAILED"
        assert ctx.backup.calls == 1
        assert ctx.client.uploads == []
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
        assert status["upload_unknown"] is False
    finally:
        ctx.host.retire()

    # Network exception after dispatch: unknown result, one attempt, cold
    # reopen does not auto resend.
    ctx = _host(tmp_path / "unknown")
    try:
        ctx.client.upload_error = wb.WebdavError(
            "WEBDAV_TIMEOUT", "WebDAV 上传超时，请稍后重试"
        )
        ctx.host.start_webdav_backup(
            request_id="unknown-op", password="pw", explicit_plaintext=False
        )
        failed = _wait_phase(ctx.host, "unknown-op", {"error"})
        assert failed["phase"] == "error"
        assert len(ctx.client.uploads) == 0
        ctx.client.upload_error = None
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
        assert status["upload_unknown"] is True
        assert status["has_unuploaded_changes"] is True
        ctx.host.retire()
        cold = mh.MaintenanceHost(
            backup_service=ctx.backup,
            restore_core=None,
            webdav_store=ctx.store,
            webdav_client_factory=lambda _endpoint: ctx.client,
            webdav_work_root=tmp_path / "unknown" / "webdav-work",
            schedule_store=ctx.schedule_store,
            continuity_store=cs.ContinuityStore(ctx.cred_root),
        )
        try:
            status = cold.continuity_status()
            assert status["upload_unknown"] is True
            assert status["covered_change_seq"] is None
            assert cold._ops == {}
            assert ctx.client.uploads == []
        finally:
            cold.retire()
    finally:
        ctx.host.retire()


def test_config_generation_pending_network_recheck_and_old_target_isolated(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path)
    try:
        # A confirmed K under C1.
        ctx.host.start_webdav_backup(
            request_id="c1-backup", password="pw", explicit_plaintext=False
        )
        seed_status = _wait_phase(ctx.host, "c1-backup", {"completed", "error"})
        assert seed_status["phase"] == "completed", seed_status["error"]
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 7
        old_upload_at = status["confirmed_upload_at"]
        old_gen = ctx.store.load().config_generation
        assert old_gen

        # Re-saving identical values rotates C and does not inherit old K.
        result = ctx.host.save_webdav_config(
            url="https://dav.example/backup/",
            username="teacher",
            password="secret",
        )
        assert result["ok"] is True
        new_gen = ctx.store.load().config_generation
        assert new_gen and new_gen != old_gen
        status = ctx.host.continuity_status()
        assert status["config_pending"] is False
        assert status["covered_change_seq"] is None
        assert status["confirmed_upload_at"] is None
        assert status["adopted_at"] is None
        ctx.host.wait_webdav_check()

        # Network returns after an active operation began: recheck refuses save.
        ctx.backup.gate.clear()
        ctx.client.ensure_gate = threading.Event()
        ctx.client.ensure_entered.clear()
        save_result = {}

        def save_second():
            try:
                ctx.host.save_webdav_config(
                    url="https://other.example/dav/",
                    username="teacher2",
                    password="secret2",
                )
            except BaseException as exc:  # noqa: BLE001
                save_result["error"] = exc

        saver = threading.Thread(target=save_second, daemon=True)
        saver.start()
        assert ctx.client.ensure_entered.wait(10.0)
        ctx.host.start_webdav_backup(
            request_id="busy-during-config-network",
            password="pw",
            explicit_plaintext=False,
        )
        assert ctx.backup.entered.wait(10.0)
        ctx.client.ensure_gate.set()
        saver.join(10.0)
        assert not saver.is_alive()
        error = save_result.get("error")
        assert isinstance(error, mh.MaintenanceHostError)
        assert error.code == "WEBDAV_BUSY"
        assert ctx.store.load().url == "https://dav.example/backup/"
        ctx.client.ensure_gate = None
        ctx.backup.gate.set()
        assert _wait_phase(
            ctx.host, "busy-during-config-network", {"completed", "error"}
        )["phase"] == "completed"

        # Simulate crash after pending marker before credential replacement.
        store = ctx.store
        current_gen = store.load().config_generation
        target2 = cs.target_key(
            "webdav", "https://crash.example/dav/", "teacher3"
        )
        ctx.ledger.mark_config_pending(
            "webdav",
            old_generation=current_gen,
            new_generation="crash-new-generation",
            target=target2,
        )
        ctx.host.retire()
        cold = mh.MaintenanceHost(
            backup_service=ctx.backup,
            restore_core=None,
            webdav_store=store,
            webdav_client_factory=lambda _endpoint: ctx.client,
            webdav_work_root=tmp_path / "webdav-work",
            schedule_store=ctx.schedule_store,
            continuity_store=cs.ContinuityStore(ctx.cred_root),
        )
        try:
            pending = cold.continuity_status()
            assert pending["config_pending"] is True
            assert pending["covered_change_seq"] is None
            assert pending["reasons"] == ["CONTINUITY_CONFIG_PENDING"]
            uploads_before = len(ctx.client.uploads)
            with pytest.raises(mh.MaintenanceHostError) as denied:
                cold.start_webdav_backup(
                    request_id="blocked-by-pending-config",
                    password="pw",
                    explicit_plaintext=False,
                )
            assert denied.value.code == "CONTINUITY_CONFIG_PENDING"
            assert len(ctx.client.uploads) == uploads_before
            # Explicit re-save confirms a fresh generation and clears pending.
            fixed = cold.save_webdav_config(
                url="https://dav.example/backup/",
                username="teacher",
                password="secret",
            )
            assert fixed["ok"] is True
            assert cold.continuity_status()["config_pending"] is False
            assert store.load().config_generation not in (
                current_gen,
                "crash-new-generation",
            )
        finally:
            cold.retire()
        _ = old_upload_at
    finally:
        ctx.host.retire()


def test_schedule_binding_before_start_and_old_same_revision_rejected(
    tmp_path, memory_dpapi
):
    schedule = bc.BackupSchedule(
        enabled=True,
        destination="webdav",
        revision=17,
        encrypted=False,
        interval_hours=6,
        policy_generation="policy-17",
    )
    ctx = _host(tmp_path, n=7, schedule=schedule)
    try:
        host = ctx.host
        ctx.client.upload_gate = threading.Event()
        ctx.client.upload_entered.clear()
        plan = host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        assert plan == {"mode": "full", "reason": "first"}
        assert ctx.client.upload_entered.wait(10.0)
        with host._lock:
            scheduled_ops = [
                op for op in host._ops.values() if op.get("_scheduled")
            ]
        assert len(scheduled_ops) == 1
        op = scheduled_ops[0]
        assert op["_schedule_revision"] == 17
        assert op["_schedule_policy_generation"] == "policy-17"
        assert op["_schedule_destination"] == "webdav"
        assert op["_schedule_config_generation"]
        assert op["_scheduled"]
        ctx.client.upload_gate.set()
        completed = _wait_phase(host, op["request_id"], {"completed", "error"})
        assert completed["phase"] == "completed"
        loaded = ctx.schedule_store.load()
        assert loaded.last_success_name == ctx.client.uploads[0]["name"]
        first_success = loaded.last_success_name
        status = host.continuity_status()
        assert status["covered_change_seq"] == 7
        assert status["confirmed_upload_at"]

        # Manual backup never gets plan write authority.
        ctx.client.upload_gate = None
        host.start_webdav_backup(
            request_id="manual-no-plan",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(host, "manual-no-plan", {"completed", "error"})[
            "phase"
        ] == "completed"
        assert ctx.schedule_store.load().last_success_name == first_success

        # Cancellation settles without recording plan success or failure.
        with host._lock:
            before_ids = set(host._ops)
        ctx.backup.gate.clear()
        ctx.backup.entered.clear()
        host._run_schedule_tick(
            now=datetime.now(timezone.utc) + timedelta(days=2)
        )
        assert ctx.backup.entered.wait(10.0)
        with host._lock:
            failing = next(
                op
                for op in host._ops.values()
                if op["operation_id"] not in before_ids and op.get("_scheduled")
            )
        failed_id = failing["operation_id"]
        failing["_cancel"].set()
        ctx.backup.gate.set()
        failed = _wait_phase(host, failing["request_id"], {"cancelled", "error"})
        assert failed["phase"] == "cancelled"
        assert ctx.schedule_store.load().failure_count == 0
        assert ctx.schedule_store.load().last_success_name == first_success
        # A late success/failure for the canceled old op cannot change plan.
        before = ctx.schedule_store.load().as_record()
        host._record_scheduled_success(
            "late-old-name.kgmbackup",
            destination="webdav",
            full=True,
            revision=17,
            operation_id=failed_id,
        )
        host._record_scheduled_failure(
            "LATE_OLD_FAILURE", revision=17, operation_id=failed_id
        )
        after = ctx.schedule_store.load().as_record()
        assert after == before
    finally:
        ctx.host.retire()


def test_reconcile_startup_restore_commit_and_rollback_restore_old_generation(
    tmp_path, memory_dpapi
):
    # Direct ledger adoption/generation behavior with a pending restore.
    ctx = _host(tmp_path / "host", n=7)
    try:
        old_state = ctx.ledger.load()
        old_g = old_state["generation"]
        ctx.host.start_webdav_backup(
            request_id="seed", password="pw", explicit_plaintext=False
        )
        seed_status = _wait_phase(ctx.host, "seed", {"completed", "error"})
        assert seed_status["phase"] == "completed", seed_status["error"]
        upload_at = ctx.host.continuity_status()["confirmed_upload_at"]
        old_g = ctx.ledger.load()["generation"]
    finally:
        ctx.host.retire()

    ledger = cs.ContinuityStore(ctx.cred_root)
    package_sha = "2" * 64
    transition_dict = {
        "operation_id": "r" * 32,
        "snapshot_id": "s" * 32,
        "package_sha256": package_sha,
        "package_bytes": 123,
        "source_revision": "rev",
        "target_revision": "rev",
        "source_continuity": {"lineage_id": LINEAGE, "change_seq": 7},
        "old_continuity": {"lineage_id": LINEAGE, "change_seq": 7},
        "target_continuity": {"lineage_id": LINEAGE, "change_seq": 7},
        "source_identity": {},
    }

    class Transition:
        def as_dict(self):
            return dict(transition_dict)

    origin = ctx.client.uploads[0]["name"]
    target = cs.target_key("webdav", "https://dav.example/backup/", "teacher")
    ledger.set_restore_context(
        "r" * 32,
        {
            "trusted": True,
            "kind": "webdav",
            "target": target,
            "config_generation": ctx.store.load().config_generation,
            "package_sha256": package_sha,
            "package_size": 123,
            "snapshot_id": "s" * 32,
            "target_name": origin,
        },
    )
    ledger.restore_pending(Transition())
    assert ledger.status(current_n=7)["restore_pending"] is True
    assert ledger.status(current_n=7)["covered_change_seq"] is None
    ledger.restore_installed(Transition())
    ledger.restore_reopened(Transition())
    ledger.restore_committed(Transition())
    committed = ledger.load()
    assert committed["device_id"] == old_state["device_id"]
    assert committed["generation"] != old_g
    assert committed["profile_id"] == LINEAGE
    status = ledger.status(
        current_n=7,
        targets=[
            {
                "kind": "webdav",
                "target": target,
                "config_generation": ctx.store.load().config_generation,
            }
        ],
    )
    assert status["covered_change_seq"] == 7
    assert status["adopted_at"] is not None
    assert status["confirmed_upload_at"] == upload_at
    assert status["has_unuploaded_changes"] is False

    # Rollback outcome restores the old generation and coverage; reopen/pending
    # failure remains isolated until resolved.
    second = dict(transition_dict)
    second["operation_id"] = "q" * 32
    second["snapshot_id"] = "t" * 32

    class Second:
        def as_dict(self):
            return dict(second)

    ledger.restore_pending(Second())
    generation_before = ledger.load()["generation"]
    assert ledger.status(current_n=7)["covered_change_seq"] is None
    ledger.restore_failed(Second(), "rolled_back")
    assert ledger.load()["generation"] == generation_before
    restored = ledger.status(
        current_n=7,
        targets=[
            {
                "kind": "webdav",
                "target": target,
                "config_generation": ctx.store.load().config_generation,
            }
        ],
    )
    assert restored["covered_change_seq"] == 7

    third = dict(transition_dict)
    third["operation_id"] = "p" * 32
    third["snapshot_id"] = "u" * 32

    class Third:
        def as_dict(self):
            return dict(third)

    ledger.restore_pending(Third())
    ledger.restore_failed(Third(), "reopen_failed")
    assert ledger.load()["restore"]["state"] == "recovery_required"
    assert ledger.status(current_n=7)["covered_change_seq"] is None
    assert ledger.resolve_startup_restore_failure("p" * 32, "rolled_back")
    again = ledger.status(
        current_n=7,
        targets=[
            {
                "kind": "webdav",
                "target": target,
                "config_generation": ctx.store.load().config_generation,
            }
        ],
    )
    assert again["covered_change_seq"] == 7


def test_target_key_canonical_and_archive_change_isolates_old_scope(tmp_path):
    canonical = cs.target_key(
        "webdav", " HTTPS://DAV.Example:443/backup ", " teacher "
    )
    assert canonical == cs.target_key(
        "webdav", "https://dav.example/backup/", "teacher"
    )
    assert canonical != cs.target_key(
        "nextcloud", "https://dav.example/backup/", "teacher"
    )
    assert canonical != cs.target_key(
        "webdav", "https://dav.example:8443/backup/", "teacher"
    )
    assert canonical != cs.target_key(
        "webdav", "https://dav.example/other/", "teacher"
    )
    assert canonical != cs.target_key(
        "webdav", "https://dav.example/backup/", "other"
    )
    for bad in (None, "", "teacher:bad"):
        with pytest.raises(cs.ContinuityStoreError):
            cs.target_key("webdav", "https://dav.example/backup/", bad)

    cred_root = tmp_path / "cred"
    ledger = cs.ContinuityStore(cred_root)
    first = ledger.sync_archive(LINEAGE, observed_n=7)
    device = first["device_id"]
    generation = first["generation"]
    target = canonical
    ledger.begin_operation(
        "old-op",
        kind="backup",
        category="webdav",
        target=target,
        config_generation="cfg-1",
        request_id="old-request",
    )
    ledger.freeze_operation(
        "old-op",
        snapshot_id="a" * 32,
        n=7,
        package_sha256="1" * 64,
        package_size=12,
        target_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
        lineage_id=LINEAGE,
    )
    ledger.mark_uploading(
        "old-op",
        package_sha256="1" * 64,
        package_size=12,
        target_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
    )
    confirmed = ledger.record_upload_proof(
        "old-op",
        remote_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
        remote_size=12,
        remote_sha256="1" * 64,
    )
    assert confirmed["updated_k"] is True
    same_archive = ledger.sync_archive(LINEAGE, observed_n=8)
    assert same_archive["device_id"] == device
    assert same_archive["generation"] == generation
    status = ledger.status(
        current_n=8,
        targets=[
            {"kind": "webdav", "target": target, "config_generation": "cfg-1"}
        ],
    )
    assert status["covered_change_seq"] == 7
    assert status["has_unuploaded_changes"] is True

    changed = ledger.sync_archive("e" * 32, observed_n=7)
    assert changed["device_id"] == device
    assert changed["generation"] != generation
    fresh = ledger.status(
        current_n=7,
        targets=[
            {"kind": "webdav", "target": target, "config_generation": "cfg-1"}
        ],
    )
    assert fresh["covered_change_seq"] is None
    assert fresh["has_unuploaded_changes"] is True
    late = ledger.record_upload_proof(
        "old-op",
        remote_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
        remote_size=12,
        remote_sha256="1" * 64,
    )
    assert late["state"] == "stale"
    assert late["updated_k"] is False
    again = ledger.status(
        current_n=7,
        targets=[
            {"kind": "webdav", "target": target, "config_generation": "cfg-1"}
        ],
    )
    assert again["covered_change_seq"] is None
    cleared = ledger.sync_archive(None, observed_n=0)
    assert cleared["device_id"] == device
    assert cleared["generation"] not in (generation, changed["generation"])
    assert cleared["profile_id"] is None
    cleared_status = ledger.status(
        current_n=0,
        targets=[
            {"kind": "webdav", "target": target, "config_generation": "cfg-1"}
        ],
    )
    assert cleared_status["covered_change_seq"] is None
    assert cleared_status["state"] == "uncovered"


def test_local_list_download_preview_and_cancel_do_not_change_k(
    tmp_path, memory_dpapi, monkeypatch
):
    ctx = _host(tmp_path, n=7, proof_kind="sha256")
    try:
        ctx.host.start_webdav_backup(
            request_id="k7", password="pw", explicit_plaintext=False
        )
        assert _wait_phase(ctx.host, "k7", {"completed", "error"})[
            "phase"
        ] == "completed"
        baseline = ctx.host.continuity_status()
        assert baseline["covered_change_seq"] == 7
        upload_time = baseline["confirmed_upload_at"]
        assert upload_time

        # Local folder success is recorded separately and never clears or
        # advances WebDAV coverage.
        local_pkg = tmp_path / "local-out" / (
            "kgm-backup-20261231T130000Z-" + "7" * 32 + ".kgmbackup"
        )
        target = ctx.host.register_target(local_pkg, local_pkg.name)
        ctx.host.start_backup(
            request_id="local-ok",
            target_id=target["target_id"],
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(ctx.host, "local-ok", {"completed", "error"})[
            "phase"
        ] == "completed"
        assert local_pkg.is_file()
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 7
        assert status["confirmed_upload_at"] == upload_time
        assert status["last_local_backup_at"] is not None
        assert status["has_unuploaded_changes"] is False

        listing = ctx.host.webdav_list_versions()
        assert [item["name"] for item in listing["versions"]] == [
            ctx.client.uploads[-1]["name"]
        ]
        assert ctx.host.continuity_status()["covered_change_seq"] == 7
        assert ctx.host.continuity_status()["confirmed_upload_at"] == upload_time

        name = "kgm-backup-20261231T120000Z-" + "b" * 32 + ".kgmbackup"
        ctx.host.start_webdav_download(
            request_id="download-ok",
            version_name=name,
            endpoint_fingerprint=listing["endpoint_fingerprint"],
        )
        downloaded = _wait_phase(
            ctx.host, "download-ok", {"downloaded", "error"}
        )
        assert downloaded["phase"] == "downloaded"
        assert ctx.host.continuity_status()["covered_change_seq"] == 7
        assert ctx.host.continuity_status()["confirmed_upload_at"] == upload_time

        work_root = tmp_path / "webdav-work"
        ctx.client.download_gate = threading.Event()
        ctx.client.download_entered.clear()
        ctx.host.start_webdav_download(
            request_id="download-cancel",
            version_name=name,
            endpoint_fingerprint=listing["endpoint_fingerprint"],
        )
        assert ctx.client.download_entered.wait(10.0)
        assert ctx.host.cancel({"request_id": "download-cancel"})["accepted"]
        ctx.client.download_gate.set()
        cancelled = _wait_phase(
            ctx.host, "download-cancel", {"cancelled", "error"}
        )
        assert cancelled["phase"] == "cancelled"
        _wait_until(
            lambda: not list(work_root.glob("webdav-download-*")),
            label="download cancellation cleanup after worker exit",
        )
        ctx.client.download_gate = None
        assert ctx.host.continuity_status()["covered_change_seq"] == 7
        assert ctx.host.continuity_status()["confirmed_upload_at"] == upload_time

        class PreviewCore:
            def preview(
                self,
                path,
                password,
                *,
                operation_id,
                cancel,
                progress,
            ):
                return {
                    "package_sha256": "9" * 64,
                    "package_bytes": 123,
                    "snapshot_id": "8" * 32,
                    "encrypted": False,
                }

        selection_file = tmp_path / "preview.kgmbackup"
        selection_file.write_bytes(b"preview-only")
        selection = ctx.host.register_selection(
            selection_file, selection_file.name, False
        )
        monkeypatch.setattr(
            ctx.host,
            "_resolve_selection_for_preview",
            lambda op, path, password=None: (path, None),
        )
        ctx.host.restore_core = PreviewCore()
        ctx.host.start_restore_verify(
            request_id="preview-only",
            selection_id=selection["selection_id"],
            password=None,
        )
        previewed = _wait_phase(ctx.host, "preview-only", {"preview", "error"})
        assert previewed["phase"] == "preview", previewed.get("error")
        preview_status = ctx.host.continuity_status()
        assert preview_status["covered_change_seq"] == 7
        assert preview_status["confirmed_upload_at"] == upload_time
        assert preview_status["last_local_backup_at"] == (
            status["last_local_backup_at"]
        )
    finally:
        ctx.host.retire()


def test_mark_uploading_failure_and_package_mismatch_send_zero(tmp_path, memory_dpapi):
    ctx = _host(tmp_path / "mark", n=7)
    try:
        ctx.ledger.mark_uploading = lambda *_a, **_k: (_ for _ in ()).throw(  # type: ignore[method-assign]
            cs.ContinuityStoreError(
                "CONTINUITY_LEDGER_WRITE_FAILED", "denied"
            )
        )
        ctx.host.start_webdav_backup(
            request_id="mark-fail",
            password="pw",
            explicit_plaintext=False,
        )
        failed = _wait_phase(ctx.host, "mark-fail", {"error"})
        assert failed["error"]["code"] == "CONTINUITY_LEDGER_WRITE_FAILED"
        assert ctx.backup.calls == 1
        assert ctx.client.uploads == []
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
        assert status["upload_unknown"] is False
    finally:
        ctx.host.retire()

    ctx = _host(tmp_path / "mismatch", n=7)
    try:
        original_create = ctx.backup.create

        def wrong_sha(target, **kwargs):
            result = original_create(target, **kwargs)
            result.sha256 = "0" * 64
            return result

        ctx.backup.create = wrong_sha  # type: ignore[method-assign]
        ctx.host.start_webdav_backup(
            request_id="freeze-mismatch",
            password="pw",
            explicit_plaintext=False,
        )
        failed = _wait_phase(ctx.host, "freeze-mismatch", {"error"})
        assert failed["error"]["code"] == "CONTINUITY_FREEZE_FAILED"
        assert ctx.backup.calls == 1
        assert ctx.client.uploads == []
        assert ctx.host.continuity_status()["covered_change_seq"] is None
    finally:
        ctx.host.retire()


def test_out_of_order_old_upload_cannot_regress_series_k_or_time(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path, n=6)
    try:
        ctx.host.start_webdav_backup(
            request_id="seed-6", password="pw", explicit_plaintext=False
        )
        assert _wait_phase(ctx.host, "seed-6", {"completed", "error"})[
            "phase"
        ] == "completed"
        gate7 = threading.Event()
        ctx.client.upload_gates = [gate7]
        ctx.client.upload_entered.clear()
        _set_n(ctx.db_path, 7)
        ctx.backup.n = 7
        ctx.host.start_webdav_backup(
            request_id="slow-7", password="pw", explicit_plaintext=False
        )
        assert ctx.client.upload_entered.wait(10.0)
        _set_n(ctx.db_path, 8)
        ctx.backup.n = 8
        ctx.client.upload_entered.clear()
        # WD2: a same-scope operation with an unresolved uploading publish
        # must refuse a second manual publish; no duplicate concurrent upload.
        with pytest.raises(mh.MaintenanceHostError) as pending:
            ctx.host.start_webdav_backup(
                request_id="fast-8-blocked",
                password="pw",
                explicit_plaintext=False,
            )
        assert pending.value.code == "WEBDAV_PUBLISH_PENDING"
        assert len(ctx.client.uploads) == 1
        gate7.set()
        assert _wait_phase(ctx.host, "slow-7", {"completed", "error"})[
            "phase"
        ] == "completed"
        status7 = ctx.host.continuity_status()
        assert status7["covered_change_seq"] == 7
        assert len(ctx.client.uploads) == 2

        # After the first operation is confirmed, the next publish is allowed
        # and a late duplicate proof of the older point cannot regress K/time.
        ctx.client.upload_entered.clear()
        ctx.host.start_webdav_backup(
            request_id="fast-8", password="pw", explicit_plaintext=False
        )
        fast8_status = _wait_phase(
            ctx.host, "fast-8", {"completed", "error"}
        )
        assert fast8_status["phase"] == "completed", fast8_status.get("error")
        status8 = ctx.host.continuity_status()
        assert status8["covered_change_seq"] == 8
        time8 = status8["confirmed_upload_at"]
        series8 = ctx.host._webdav_series_head(ctx.store)
        assert series8 == ctx.client.uploads[-1]["name"]
        slow_op = next(
            op for op in ctx.host._ops.values() if op["request_id"] == "slow-7"
        )
        duplicate = ctx.ledger.record_upload_proof(
            slow_op["operation_id"],
            remote_name=ctx.client.uploads[1]["name"],
            remote_size=len(ctx.client.uploads[1]["bytes"]),
            remote_sha256=ctx.client.uploads[1]["sha256"],
        )
        assert duplicate["state"] == "confirmed"
        assert duplicate["updated_k"] is False
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 8
        assert status["confirmed_upload_at"] == time8
        assert status["upload_unknown"] is False
        assert ctx.host._webdav_series_head(ctx.store) == series8
        assert len(ctx.client.uploads) == 3
    finally:
        ctx.host.retire()


def test_host_retirement_invalidates_inflight_scheduled_operation(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path, n=7, schedule=_webdav_schedule())
    gate = threading.Event()
    ctx.client.upload_gate = gate
    try:
        ctx.client.upload_entered.clear()
        ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        assert ctx.client.upload_entered.wait(10.0)
        op = _scheduled_ops(ctx.host)[0]
        before_schedule = ctx.schedule_store.load().as_record()
        ctx.host.retire()
        gate.set()
        failed = _wait_phase(ctx.host, op["request_id"], {"error"})
        assert failed["error"]["code"] == "CONTINUITY_SCOPE_CHANGED"
        assert ctx.schedule_store.load().as_record() == before_schedule
        ledger_op = ctx.ledger.load()["operations"][op["operation_id"]]
        assert ledger_op["stage"] == "stale"
        assert ledger_op["last_error"] == "HOST_RETIRED"
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
    finally:
        gate.set()
        ctx.host.retire()


def test_lc_multiversion_remote_rejection_cleans_staging_after_worker_exit(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "lc", n=7)
    try:
        ctx.host.start_webdav_backup(
            request_id="seed-lc-k7",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(ctx.host, "seed-lc-k7", {"completed", "error"})[
            "phase"
        ] == "completed"
        before = ctx.host.continuity_status()
        assert before["covered_change_seq"] == 7
        head_name = (
            "kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup"
        )
        parent_name = (
            "kgm-backup-20261230T120000Z-" + "c" * 32 + ".kgmbackup"
        )
        head_path = tmp_path / "lc" / head_name
        head_path.write_bytes(b"synthetic-incremental-head")
        endpoint = ctx.store.load()
        selection = ctx.host.register_selection(
            head_path, head_name, False
        )
        selection_id = selection["selection_id"]
        ctx.host._remote_selections[selection_id] = {
            "category": "webdav",
            "target": cs.target_key(
                "webdav", endpoint.url, endpoint.username
            ),
            "config_generation": endpoint.config_generation,
            "version_name": head_name,
            "sha256": hashlib.sha256(head_path.read_bytes()).hexdigest(),
            "endpoint": endpoint,
            "fingerprint": ctx.host._endpoint_fingerprint(endpoint),
            "staged_path": head_path,
        }
        ctx.host.incremental_module = SimpleNamespace(
            inspect_incremental=lambda _path: {"parent_name": parent_name},
            materialize_incremental=lambda *_a, **_k: None,
        )
        ctx.client.versions = []
        ctx.host.restore_core = SimpleNamespace(
            preview=lambda *_a, **_k: {"not_reached": True}
        )
        ctx.host.start_restore_verify(
            request_id="lc-multiversion-reject",
            selection_id=selection_id,
            password=None,
        )
        rejected = _wait_phase(
            ctx.host, "lc-multiversion-reject", {"error"}
        )
        assert rejected["error"]["code"] == "BACKUP_CHAIN_BROKEN"
        work_root = tmp_path / "incremental-work"
        _wait_until(
            lambda: not list(work_root.glob("restore-materialize-*")),
            label="incremental rejection cleanup after worker exit",
        )
        assert ctx.host.continuity_status()["covered_change_seq"] == (
            before["covered_change_seq"]
        )
        assert ctx.host.continuity_status()["confirmed_upload_at"] == (
            before["confirmed_upload_at"]
        )
    finally:
        ctx.host.retire()


def test_status_bridge_is_safe_and_minimal(tmp_path, memory_dpapi):
    import d1_host_api

    ctx = _host(tmp_path, n=7)
    try:
        ctx.host.start_webdav_backup(
            request_id="bridge-k7", password="pw", explicit_plaintext=False
        )
        assert _wait_phase(ctx.host, "bridge-k7", {"completed", "error"})[
            "phase"
        ] == "completed"
        status = ctx.host.continuity_status()
        expected_keys = {
            "available",
            "state",
            "local_change_seq",
            "covered_change_seq",
            "has_unuploaded_changes",
            "confirmed_upload_at",
            "adopted_at",
            "upload_unknown",
            "uploading",
            "restore_pending",
            "config_pending",
            "last_local_backup_at",
            "last_plan_success_at",
            "last_failure",
            "reasons",
        }
        assert set(status) == expected_keys
        state = ctx.ledger.load()
        operation_ids = list(state["operations"])
        rendered = json.dumps(status, ensure_ascii=False)
        for secret in (
            "teacher",
            "secret",
            "dav.example",
            ctx.db_path.name,
            str(ctx.cred_root),
            state["device_id"],
            state["generation"],
            cs.target_key(
                "webdav",
                "https://dav.example/backup/",
                "teacher",
            ),
            *operation_ids,
            "continuity.json",
        ):
            assert secret not in rendered

        assert "get_backup_continuity_status" in d1_host_api.BRIDGE_ALLOWED_ENDPOINTS
        assert "get_continuity_status" in d1_host_api.BRIDGE_ALLOWED_ENDPOINTS
        api = object.__new__(d1_host_api.D1HostApi)
        api._retired = False
        api._maintenance_host = ctx.host
        assert api.get_backup_continuity_status() == status
        assert api.get_continuity_status() == status
        api._retired = True
        retired = api.get_continuity_status()
        assert retired["state"] == "unavailable"
        assert retired["reasons"] == ["HOST_RETIRED"]
        assert retired["has_unuploaded_changes"] is None
        api._retired = False
        api._maintenance_host = None
        unavailable = api.get_backup_continuity_status()
        assert unavailable["reasons"] == ["HOST_CORE_UNAVAILABLE"]
    finally:
        ctx.host.retire()


def test_proof_write_failure_keeps_prior_k_unknown_and_cold_open_no_resend(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path, n=6)
    try:
        ctx.host.start_webdav_backup(
            request_id="seed-k6", password="pw", explicit_plaintext=False
        )
        assert _wait_phase(ctx.host, "seed-k6", {"completed", "error"})[
            "phase"
        ] == "completed"
        old_at = ctx.host.continuity_status()["confirmed_upload_at"]
        _set_n(ctx.db_path, 7)
        ctx.backup.n = 7
        original_record = ctx.ledger.record_upload_proof

        def fail_record(*_args, **_kwargs):
            raise cs.ContinuityStoreError(
                "CONTINUITY_LEDGER_WRITE_FAILED", "disk denied"
            )

        ctx.ledger.record_upload_proof = fail_record  # type: ignore[method-assign]
        ctx.host.start_webdav_backup(
            request_id="proof-write-fail",
            password="pw",
            explicit_plaintext=False,
        )
        finished = _wait_phase(
            ctx.host, "proof-write-fail", {"completed", "error"}
        )
        assert finished["phase"] == "completed"
        assert finished["error"] is None
        assert len(ctx.client.uploads) == 2
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 6
        assert status["confirmed_upload_at"] == old_at
        assert status["has_unuploaded_changes"] is True
        assert status["upload_unknown"] is True
        assert status["uploading"] is False
        assert status["reasons"] == ["UPLOAD_RESULT_UNKNOWN"]
        ctx.host.retire()

        cold = mh.MaintenanceHost(
            backup_service=ctx.backup,
            restore_core=None,
            webdav_store=ctx.store,
            webdav_client_factory=lambda _endpoint: ctx.client,
            webdav_work_root=tmp_path / "webdav-work",
            schedule_store=ctx.schedule_store,
            continuity_store=cs.ContinuityStore(ctx.cred_root),
        )
        try:
            cold_status = cold.continuity_status()
            assert cold_status["covered_change_seq"] == 6
            assert cold_status["confirmed_upload_at"] == old_at
            assert cold_status["upload_unknown"] is True
            assert cold_status["reasons"] == ["UPLOAD_RESULT_UNKNOWN"]
            assert cold._ops == {}
            assert len(ctx.client.uploads) == 2
        finally:
            cold.retire()
        _ = original_record
    finally:
        ctx.host.retire()


def _webdav_schedule(*, enabled=True, revision=17):
    return bc.BackupSchedule(
        enabled=enabled,
        destination="webdav",
        revision=revision,
        encrypted=False,
        interval_hours=6,
        policy_generation="policy-17",
    )


def test_schedule_revision_17_fast_success_settles_once(tmp_path, memory_dpapi):
    ctx = _host(tmp_path, n=7, schedule=_webdav_schedule())
    try:
        plan = ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        assert plan == {"mode": "full", "reason": "first"}
        ops = _scheduled_ops(ctx.host)
        assert len(ops) == 1
        op = ops[0]
        assert op["_schedule_revision"] == 17
        assert op["_schedule_policy_generation"] == "policy-17"
        assert op["_schedule_destination"] == "webdav"
        assert op["_schedule_config_generation"] == (
            ctx.store.load().config_generation
        )
        completed = _wait_phase(
            ctx.host, op["request_id"], {"completed", "error"}
        )
        assert completed["phase"] == "completed", completed.get("error")
        loaded = _wait_until(
            lambda: ctx.schedule_store.load().last_success_name
            and ctx.schedule_store.load(),
            label="schedule success",
        )
        assert len(ctx.client.uploads) == 1
        assert loaded.last_success_name == ctx.client.uploads[0]["name"]
        assert loaded.revision == 17
        assert loaded.failure_count == 0
        assert op["_schedule_settled"] is True
        assert op["_schedule_settled_result"] == "success"
        ledger_state = ctx.ledger.load()
        assert ledger_state["plan_success"]["destination"] == "webdav"
        assert ledger_state["plan_success"]["name"] == loaded.last_success_name
        assert ctx.host.continuity_status()["covered_change_seq"] == 7

        before = loaded.as_record()
        ctx.host._record_scheduled_success(
            "duplicate.kgmbackup",
            destination="webdav",
            full=True,
            revision=17,
            operation_id=op["operation_id"],
        )
        assert ctx.schedule_store.load().as_record() == before
    finally:
        ctx.host.retire()


def test_schedule_start_failure_records_one_failure_and_no_worker(
    tmp_path, memory_dpapi, monkeypatch
):
    ctx = _host(tmp_path, n=7, schedule=_webdav_schedule())
    try:
        original_start = threading.Thread.start

        def fail_start(thread):
            if thread.name.startswith("maintenance-webdav-backup"):
                raise RuntimeError("synthetic thread start failure")
            return original_start(thread)

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", fail_start)
            plan = ctx.host._run_schedule_tick(
                now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
            )
        assert plan is None
        record = ctx.schedule_store.load()
        assert record.failure_count == 1
        assert record.last_error == "HOST_WORKER_START_FAILED"
        assert record.retry_after_at is not None
        assert record.last_success_name is None
        assert ctx.backup.calls == 0
        assert ctx.client.uploads == []
        active = [
            op
            for op in ctx.host._ops.values()
            if op["kind"] in ("backup", "restore")
            and op["phase"] not in mh._TERMINAL
        ]
        assert active == []
        ledger_ops = ctx.ledger.load()["operations"]
        assert len(ledger_ops) == 1
        assert next(iter(ledger_ops.values()))["stage"] == "failed"
        status = ctx.host.continuity_status()
        assert status["upload_unknown"] is False
    finally:
        ctx.host.retire()


def test_schedule_explicit_failure_backs_off_once_and_late_cannot_rewrite(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path, n=7, schedule=_webdav_schedule())
    try:
        ctx.backup.error = mh.MaintenanceHostError(
            "SYNTHETIC_BACKUP_FAILED", "synthetic failure"
        )
        plan = ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        assert plan == {"mode": "full", "reason": "first"}
        op = _scheduled_ops(ctx.host)[0]
        failed = _wait_phase(ctx.host, op["request_id"], {"error"})
        assert failed["error"]["code"] == "SYNTHETIC_BACKUP_FAILED"
        loaded = _wait_until(
            lambda: ctx.schedule_store.load().failure_count == 1
            and ctx.schedule_store.load(),
            label="schedule failure",
        )
        assert loaded.last_error == "SYNTHETIC_BACKUP_FAILED"
        assert loaded.last_success_name is None
        assert loaded.retry_after_at is not None
        assert loaded.revision == 17
        assert ctx.backup.calls == 0
        assert ctx.client.uploads == []
        before = loaded.as_record()
        ctx.host._record_scheduled_success(
            "late.kgmbackup",
            destination="webdav",
            full=True,
            revision=17,
            operation_id=op["operation_id"],
        )
        ctx.host._record_scheduled_failure(
            "LATE_FAILURE",
            revision=17,
            operation_id=op["operation_id"],
        )
        assert ctx.schedule_store.load().as_record() == before
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
        assert status["upload_unknown"] is False
    finally:
        ctx.host.retire()


def test_schedule_save_failure_fixed_warning_no_retry_and_no_plan_fact(
    tmp_path, memory_dpapi, monkeypatch
):
    ctx = _host(tmp_path, n=7, schedule=_webdav_schedule())
    try:
        warnings: list[str] = []
        with monkeypatch.context() as patch:
            patch.setattr(
                ctx.schedule_store,
                "save",
                lambda _updated: (_ for _ in ()).throw(
                    bc.BackupChainError(
                        "BACKUP_SCHEDULE_WRITE_FAILED", "disk denied"
                    )
                ),
            )
            patch.setattr(
                mh._LOGGER,
                "warning",
                lambda message, *_args, **_kwargs: warnings.append(
                    str(message)
                ),
            )
            plan = ctx.host._run_schedule_tick(
                now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
            )
            assert plan == {"mode": "full", "reason": "first"}
            op = _scheduled_ops(ctx.host)[0]
            completed = _wait_phase(
                ctx.host, op["request_id"], {"completed", "error"}
            )
            assert completed["phase"] == "completed"
        assert warnings == ["BACKUP_SCHEDULE_WRITE_FAILED"]
        record = ctx.schedule_store.load()
        assert record.revision == 17
        assert record.last_success_name is None
        assert record.failure_count == 0
        assert len(ctx.client.uploads) == 1
        assert ctx.ledger.load()["plan_success"] is None
        assert ctx.host.continuity_status()["covered_change_seq"] == 7
        before = record.as_record()
        ctx.host._record_scheduled_success(
            "late.kgmbackup",
            destination="webdav",
            full=True,
            revision=17,
            operation_id=op["operation_id"],
        )
        ctx.host._record_scheduled_failure(
            "LATE_FAILURE",
            revision=17,
            operation_id=op["operation_id"],
        )
        assert ctx.schedule_store.load().as_record() == before
        assert len(ctx.client.uploads) == 1
    finally:
        ctx.host.retire()


def test_schedule_disable_and_same_revision_old_operation_late_result(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path, n=7, schedule=_webdav_schedule())
    try:
        # Disabled/edited before validation: drop the tick with no penalty.
        stale = _webdav_schedule()
        mutated = _webdav_schedule(enabled=False, revision=18)
        ctx.schedule_store.save(mutated)
        with pytest.raises(mh.MaintenanceHostError) as stale_err:
            ctx.host._start_scheduled_backup(stale, {"mode": "full"})
        assert stale_err.value.code == "BACKUP_SCHEDULE_STALE"
        assert ctx.schedule_store.load().as_record() == mutated.as_record()
        assert ctx.client.uploads == []
        assert ctx.backup.calls == 0

        # Re-enable rev17, start gated, then disable while the worker is
        # publishing.  Coverage may commit, but the old plan result cannot
        # touch the new schedule.
        ctx.schedule_store.save(_webdav_schedule())
        ctx.backup.gate.clear()
        ctx.backup.entered.clear()
        plan = ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        assert plan == {"mode": "full", "reason": "first"}
        assert ctx.backup.entered.wait(10.0)
        op_a = _scheduled_ops(ctx.host)[0]
        disabled = _webdav_schedule(enabled=False, revision=18)
        ctx.schedule_store.save(disabled)
        ctx.backup.gate.set()
        completed = _wait_phase(
            ctx.host, op_a["request_id"], {"completed", "error"}
        )
        # WD2: disabling/changing the plan while the operation is in flight
        # stops it before the first write; no coverage or plan success lands.
        assert completed["phase"] == "error"
        assert completed["error"]["code"] == "BACKUP_SCHEDULE_STALE"
        assert ctx.client.uploads == []
        assert ctx.schedule_store.load().as_record() == disabled.as_record()
        assert ctx.host.continuity_status()["covered_change_seq"] is None
        assert ctx.ledger.load()["plan_success"] is None
        _wait_until(
            lambda: ctx.ledger.load()["operations"][op_a["operation_id"]]["stage"]
            == "failed",
            label="failed scheduled op settled in ledger",
        )

        # Restore rev17 and start a new operation.  An old operation's late
        # result must be rejected even though both report revision 17.
        ctx.schedule_store.save(_webdav_schedule())
        ctx.backup.gate.clear()
        ctx.backup.entered.clear()
        plan_b = ctx.host._run_schedule_tick(
            now=datetime.now(timezone.utc) + timedelta(hours=7)
        )
        assert plan_b is not None
        assert ctx.backup.entered.wait(10.0)
        ops = _scheduled_ops(ctx.host)
        op_b = next(op for op in ops if op is not op_a)
        assert op_b["_schedule_revision"] == 17
        assert op_b["_schedule_authority"] != op_a["_schedule_authority"]
        before_b = ctx.schedule_store.load().as_record()
        ctx.host._record_scheduled_success(
            "old-same-revision.kgmbackup",
            destination="webdav",
            full=True,
            revision=17,
            operation_id=op_a["operation_id"],
        )
        ctx.host._record_scheduled_failure(
            "OLD_SAME_REVISION_FAILURE",
            revision=17,
            operation_id=op_a["operation_id"],
        )
        assert ctx.schedule_store.load().as_record() == before_b
        ctx.backup.gate.set()
        completed_b = _wait_phase(
            ctx.host, op_b["request_id"], {"completed", "error"}
        )
        assert completed_b["phase"] == "completed"
        loaded_b = _wait_until(
            lambda: ctx.schedule_store.load().last_success_name
            and ctx.schedule_store.load(),
            label="second schedule success",
        )
        assert loaded_b.last_success_name == ctx.client.uploads[-1]["name"]
        assert loaded_b.revision == 17
        assert ctx.host.continuity_status()["covered_change_seq"] == 7
    finally:
        ctx.host.retire()


def test_config_save_gate_before_network_and_interrupted_after_write_pending(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "busy", n=7)
    try:
        ctx.backup.gate.clear()
        ctx.backup.entered.clear()
        ctx.host.start_webdav_backup(
            request_id="busy-backup",
            password="pw",
            explicit_plaintext=False,
        )
        assert ctx.backup.entered.wait(10.0)
        ensure_before = ctx.client.ensure_calls
        with pytest.raises(mh.MaintenanceHostError) as busy:
            ctx.host.save_webdav_config(
                url="https://other.example/dav/",
                username="teacher",
                password="secret",
            )
        assert busy.value.code == "WEBDAV_BUSY"
        assert ctx.client.ensure_calls == ensure_before
        ctx.backup.gate.set()
        assert _wait_phase(ctx.host, "busy-backup", {"completed", "error"})[
            "phase"
        ] == "completed"
    finally:
        ctx.host.retire()

    ctx = _host(tmp_path / "netfail", n=7)
    try:
        ctx.client.ensure_error = wb.WebdavError(
            "WEBDAV_CONNECT_FAILED", "无法连接合成服务"
        )
        with pytest.raises(mh.MaintenanceHostError) as net_error:
            ctx.host.save_webdav_config(
                url="https://dav.example/backup/",
                username="teacher",
                password="secret",
            )
        assert net_error.value.code == "WEBDAV_CONNECT_FAILED"
        assert ctx.host.continuity_status()["config_pending"] is False
        assert ctx.ledger.load()["config_transitions"] == {}
    finally:
        ctx.host.retire()

    ctx = _host(tmp_path / "completefail", n=7)
    try:
        old_gen = ctx.store.load().config_generation

        def fail_complete(*_args, **_kwargs):
            raise cs.ContinuityStoreError(
                "CONTINUITY_CONFIG_PENDING", "ledger write interrupted"
            )

        ctx.ledger.complete_config_transition = fail_complete  # type: ignore[method-assign]
        with pytest.raises(mh.MaintenanceHostError) as pending:
            ctx.host.save_webdav_config(
                url="https://dav.example/backup/",
                username="teacher",
                password="secret",
            )
        assert pending.value.code == "CONTINUITY_CONFIG_PENDING"
        written_gen = ctx.store.load().config_generation
        assert written_gen and written_gen != old_gen
        status = ctx.host.continuity_status()
        assert status["config_pending"] is True
        assert status["covered_change_seq"] is None
        assert status["reasons"] == ["CONTINUITY_CONFIG_PENDING"]
        with pytest.raises(mh.MaintenanceHostError) as blocked:
            ctx.host.start_webdav_backup(
                request_id="blocked-after-complete-fail",
                password="pw",
                explicit_plaintext=False,
            )
        assert blocked.value.code == "CONTINUITY_CONFIG_PENDING"
        assert ctx.client.uploads == []

        # Explicit save again rotates C and confirms a fresh generation.
        del ctx.ledger.complete_config_transition
        fixed = ctx.host.save_webdav_config(
            url="https://dav.example/backup/",
            username="teacher",
            password="secret",
        )
        assert fixed["ok"] is True
        fresh_gen = ctx.store.load().config_generation
        assert fresh_gen not in (old_gen, written_gen)
        status = ctx.host.continuity_status()
        assert status["config_pending"] is False
        assert status["covered_change_seq"] is None
    finally:
        ctx.host.retire()


def test_nextcloud_config_save_rotates_generation_through_ledger(
    tmp_path, memory_dpapi
):
    cred_root = tmp_path / "nc" / "cred"
    store = wc.NextcloudCredentialStore(cred_root)
    ledger = cs.ContinuityStore(cred_root)
    ctx = _host(tmp_path / "nc" / "host", n=7)
    try:
        client = FakeRemoteClient(
            wc.WebdavEndpoint(
                url="https://cloud.example/remote.php/dav/files/teacher/",
                username="teacher",
                password="secret",
            )
        )
        host = mh.MaintenanceHost(
            backup_service=ctx.backup,
            restore_core=None,
            nextcloud_store=store,
            webdav_client_factory=lambda _endpoint: client,
            webdav_work_root=tmp_path / "nc" / "work",
            schedule_store=bc.ScheduleStore(cred_root),
            continuity_store=ledger,
        )
        try:
            first = host.save_nextcloud_config(
                url="https://cloud.example/remote.php/dav/files/teacher/",
                username="teacher",
                password="secret",
            )
            assert first["ok"] is True
            gen1 = store.load().config_generation
            assert gen1 and client.ensure_calls == 1
            assert ledger.load()["configs"]["nextcloud"]["generation"] == gen1
            second = host.save_nextcloud_config(
                url="https://cloud.example/remote.php/dav/files/teacher/",
                username="teacher",
                password="secret",
            )
            assert second["ok"] is True
            gen2 = store.load().config_generation
            assert gen2 and gen2 != gen1
            assert ledger.load()["configs"]["nextcloud"]["generation"] == gen2
            assert host.continuity_status()["config_pending"] is False
        finally:
            host.retire()
    finally:
        ctx.host.retire()


def test_scheduled_7_to_8_and_manual_separation(tmp_path, memory_dpapi):
    ctx = _host(tmp_path, n=6, schedule=_webdav_schedule())
    try:
        ctx.host.start_webdav_backup(
            request_id="manual-seed-6",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(
            ctx.host, "manual-seed-6", {"completed", "error"}
        )["phase"] == "completed"
        assert ctx.host.continuity_status()["covered_change_seq"] == 6
        assert ctx.schedule_store.load().last_success_name is None

        _set_n(ctx.db_path, 7)
        ctx.backup.n = 7
        plan7 = ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        assert plan7 == {"mode": "full", "reason": "first"}
        op7 = _scheduled_ops(ctx.host)[0]
        assert _wait_phase(ctx.host, op7["request_id"], {"completed", "error"})[
            "phase"
        ] == "completed"
        loaded7 = _wait_until(
            lambda: ctx.schedule_store.load().last_success_name
            and ctx.schedule_store.load(),
            label="scheduled 7",
        )
        assert loaded7.last_success_name == ctx.client.uploads[-1]["name"]
        status7 = ctx.host.continuity_status()
        assert status7["covered_change_seq"] == 7
        assert status7["has_unuploaded_changes"] is False
        time7 = status7["confirmed_upload_at"]

        _set_n(ctx.db_path, 8)
        ctx.backup.n = 8
        plan8 = ctx.host._run_schedule_tick(
            now=datetime.now(timezone.utc) + timedelta(hours=7)
        )
        assert plan8 is not None
        ops = _scheduled_ops(ctx.host)
        op8 = next(op for op in ops if op is not op7)
        assert _wait_phase(ctx.host, op8["request_id"], {"completed", "error"})[
            "phase"
        ] == "completed"
        loaded8 = _wait_until(
            lambda: ctx.schedule_store.load().last_success_name
            == ctx.client.uploads[-1]["name"]
            and ctx.schedule_store.load(),
            label="scheduled 8",
        )
        assert loaded8.last_success_name != loaded7.last_success_name
        assert loaded8.revision == 17
        status8 = ctx.host.continuity_status()
        assert status8["covered_change_seq"] == 8
        assert status8["has_unuploaded_changes"] is False
        assert status8["confirmed_upload_at"] != time7
        assert len(ctx.client.uploads) == 3

        # A manual backup at N=9 covers K but never moves the plan anchor.
        _set_n(ctx.db_path, 9)
        ctx.backup.n = 9
        schedule_before = ctx.schedule_store.load().as_record()
        ctx.host.start_webdav_backup(
            request_id="manual-9",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(ctx.host, "manual-9", {"completed", "error"})[
            "phase"
        ] == "completed"
        assert ctx.host.continuity_status()["covered_change_seq"] == 9
        assert ctx.schedule_store.load().as_record() == schedule_before
        manual_status = ctx.host.query({"request_id": "manual-9"})["status"]
        with ctx.host._lock:
            manual_op = ctx.host._ops[manual_status["operation_id"]]
        assert not manual_op.get("_scheduled")
        assert manual_op.get("_schedule_revision") is None
    finally:
        ctx.host.retire()


def _preview_from_upload(ctx, index=0):
    upload = ctx.client.uploads[index]
    snapshot_id = f"{index + 1:032x}"
    preview = {
        "package_sha256": upload["sha256"],
        "package_bytes": len(upload["bytes"]),
        "snapshot_id": snapshot_id,
    }
    return preview, snapshot_id


def _origin_from_upload(ctx, preview, snapshot_id, *, config_generation=None):
    endpoint = ctx.store.load()
    upload_name = next(
        item["name"]
        for item in ctx.client.uploads
        if item["sha256"] == preview["package_sha256"]
    )
    return {
        "category": "webdav",
        "target": cs.target_key("webdav", endpoint.url, endpoint.username),
        "config_generation": config_generation
        if config_generation is not None
        else endpoint.config_generation,
        "version_name": upload_name,
        "sha256": preview["package_sha256"],
        "endpoint": endpoint,
        "fingerprint": ctx.host._endpoint_fingerprint(endpoint),
    }


def _transition_for(operation_id, preview, snapshot_id):
    continuity = {"lineage_id": LINEAGE, "change_seq": 7}
    return {
        "operation_id": operation_id,
        "snapshot_id": snapshot_id,
        "package_sha256": preview["package_sha256"],
        "package_bytes": preview["package_bytes"],
        "source_revision": "rev",
        "target_revision": "rev",
        "source_continuity": dict(continuity),
        "old_continuity": dict(continuity),
        "target_continuity": dict(continuity),
        "source_identity": {},
    }


def test_restore_install_commit_switches_generation_adopts_only_after_rebuild(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "install", n=7)
    try:
        ctx.host.start_webdav_backup(
            request_id="seed-install-k7",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(
            ctx.host, "seed-install-k7", {"completed", "error"}
        )["phase"] == "completed"
        before = ctx.host.continuity_status()
        old_upload_at = before["confirmed_upload_at"]
        old_state = ctx.ledger.load()
        old_device = old_state["device_id"]
        old_generation = old_state["generation"]
        preview, snapshot_id = _preview_from_upload(ctx)
        origin = _origin_from_upload(ctx, preview, snapshot_id)
        ctx.host._remote_selections["sel-install"] = origin

        with ctx.host._lock:
            op = ctx.host._new_op(
                "restore-install-request", "restore", "preview", "fp"
            )
        op["_selection_id"] = "sel-install"
        op["preview"] = preview
        transition = _transition_for(op["operation_id"], preview, snapshot_id)

        class InstallCore:
            def prepare(self, preview_obj, cancel, progress):
                return {"prepared": True}

            def install(self, prepared, hooks, cancel, progress):
                ctx.ledger.restore_pending(transition)
                return {
                    "state": "installed_retired",
                    "warnings": [],
                    "protection_display_path": "",
                }

            def reopen(self):
                ctx.ledger.restore_reopened(transition)
                return {"state": "reopened"}

            def confirm_host_rebuilt(self, operation_id):
                assert operation_id == op["operation_id"]
                ctx.ledger.restore_committed(transition)
                return {"state": "committed"}

        ctx.host.restore_core = InstallCore()
        ctx.host._run_install(op, "test-owner")
        assert op["phase"] == "completed"
        state = ctx.ledger.load()
        assert state["device_id"] == old_device
        assert state["generation"] != old_generation
        assert state["profile_id"] == LINEAGE
        assert state["restore"] is None
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 7
        assert status["has_unuploaded_changes"] is False
        assert status["adopted_at"] is not None
        assert status["confirmed_upload_at"] == old_upload_at
        assert status["restore_pending"] is False
        assert status["upload_unknown"] is False
    finally:
        ctx.host.retire()


def test_restore_untrusted_or_old_target_never_adopts_and_shows_unknown(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "untrusted", n=7)
    try:
        ctx.host.start_webdav_backup(
            request_id="seed-untrusted-k7",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(
            ctx.host, "seed-untrusted-k7", {"completed", "error"}
        )["phase"] == "completed"
        old_state = ctx.ledger.load()
        old_device = old_state["device_id"]
        old_generation = old_state["generation"]
        preview, snapshot_id = _preview_from_upload(ctx)
        stale_origin = _origin_from_upload(
            ctx,
            preview,
            snapshot_id,
            config_generation="old-config-generation",
        )
        ctx.host._remote_selections["sel-old-gen"] = stale_origin
        with ctx.host._lock:
            op = ctx.host._new_op(
                "restore-untrusted-request", "restore", "preview", "fp"
            )
        op["_selection_id"] = "sel-old-gen"
        op["preview"] = preview
        ctx.host._prepare_restore_ledger_context(op, None)
        transition = _transition_for(op["operation_id"], preview, snapshot_id)
        ctx.ledger.restore_pending(transition)
        ctx.ledger.restore_installed(transition)
        ctx.ledger.restore_reopened(transition)
        ctx.ledger.restore_committed(transition)
        state = ctx.ledger.load()
        assert state["device_id"] == old_device
        assert state["generation"] != old_generation
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
        assert status["adopted_at"] is None
        assert status["upload_unknown"] is True
        assert status["reasons"] == ["CONTINUITY_ADOPTION_UNVERIFIED"]
        assert status["last_failure"]["code"] == "CONTINUITY_ADOPTION_UNVERIFIED"
        assert state["scopes"][
            next(
                key
                for key, scope in state["scopes"].items()
                if scope["generation"] == state["generation"]
            )
        ]["coverage"]["k"] is None
    finally:
        ctx.host.retire()


def test_startup_restore_reconcile_commits_and_rolls_back_without_changing_d(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "startup", n=7)
    try:
        ctx.host.start_webdav_backup(
            request_id="seed-startup-k7",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(
            ctx.host, "seed-startup-k7", {"completed", "error"}
        )["phase"] == "completed"
        original = ctx.host.continuity_status()
        upload_at = original["confirmed_upload_at"]
        old_state = ctx.ledger.load()
        old_device = old_state["device_id"]
        old_generation = old_state["generation"]
        preview, snapshot_id = _preview_from_upload(ctx)
        origin = _origin_from_upload(ctx, preview, snapshot_id)
        transition = _transition_for("r" * 32, preview, snapshot_id)
        ctx.ledger.set_restore_context(
            "r" * 32,
            {
                "trusted": True,
                "kind": "webdav",
                "target": origin["target"],
                "config_generation": origin["config_generation"],
                "package_sha256": preview["package_sha256"],
                "package_size": preview["package_bytes"],
                "snapshot_id": snapshot_id,
                "target_name": origin["version_name"],
            },
        )
        ctx.ledger.restore_pending(transition)
        ctx.ledger.restore_installed(transition)
        assert ctx.ledger.status(
            current_n=7,
            targets=[
                {
                    "kind": "webdav",
                    "target": origin["target"],
                    "config_generation": origin["config_generation"],
                }
            ],
        )["covered_change_seq"] is None
    finally:
        ctx.host.retire()

    class StartupCore:
        def __init__(self, notice, *, commit=False):
            self.runtime = SimpleNamespace(restore_notice=notice)
            self.commit = commit

        def confirm_recovered_host_rebuilt(self, operation_id):
            assert operation_id == "r" * 32
            if not self.commit:
                return {"state": "stale"}
            ctx.ledger.restore_committed(transition)
            return {"state": "committed"}

    cold = mh.MaintenanceHost(
        backup_service=ctx.backup,
        restore_core=StartupCore(
            {"state": "installed", "operation_id": "r" * 32}, commit=True
        ),
        webdav_store=ctx.store,
        webdav_client_factory=lambda _endpoint: ctx.client,
        webdav_work_root=tmp_path / "startup" / "webdav-work",
        schedule_store=ctx.schedule_store,
        continuity_store=cs.ContinuityStore(ctx.cred_root),
    )
    try:
        result = cold.reconcile_startup_restore()
        assert result == {"state": "committed"}
        state = ctx.ledger.load()
        assert state["device_id"] == old_device
        assert state["generation"] != old_generation
        status = cold.continuity_status()
        assert status["covered_change_seq"] == 7
        assert status["adopted_at"] is not None
        assert status["confirmed_upload_at"] == upload_at
        assert status["restore_pending"] is False
    finally:
        cold.retire()

    # A second interrupted restore that rolls back keeps the existing
    # generation and its confirmed coverage; device identity is preserved.
    second_preview = dict(preview)
    second_preview["snapshot_id"] = "s" * 32
    second_transition = _transition_for("q" * 32, second_preview, "s" * 32)
    ctx.ledger.restore_pending(second_transition)
    generation_before_rollback = ctx.ledger.load()["generation"]
    cold_rollback = mh.MaintenanceHost(
        backup_service=ctx.backup,
        restore_core=StartupCore(
            {"state": "rolled_back", "operation_id": "q" * 32}, commit=False
        ),
        webdav_store=ctx.store,
        webdav_client_factory=lambda _endpoint: ctx.client,
        webdav_work_root=tmp_path / "startup" / "webdav-work",
        schedule_store=ctx.schedule_store,
        continuity_store=cs.ContinuityStore(ctx.cred_root),
    )
    try:
        result = cold_rollback.reconcile_startup_restore()
        assert result["state"] == "restored_old"
        state = ctx.ledger.load()
        assert state["device_id"] == old_device
        assert state["generation"] == generation_before_rollback
        status = cold_rollback.continuity_status()
        assert status["covered_change_seq"] == 7
        assert status["confirmed_upload_at"] == upload_at
        assert status["adopted_at"] is not None
    finally:
        cold_rollback.retire()


def test_schedule_password_policy_binding_interrupted_clear_and_recovered(
    tmp_path, memory_dpapi
):
    import backup_schedule_secret as bss

    ctx = _host(tmp_path / "host", n=7)
    secret_store = bss.ScheduleSecretStore(ctx.cred_root)
    ctx.host.schedule_secret_store = secret_store
    try:
        first = ctx.host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "webdav",
                "local_time": "18:00",
                "interval_hours": 6,
                "encrypted": True,
                "password": "schedule-pw-1",
            }
        )
        assert first["ok"] is True
        old_schedule = ctx.schedule_store.load()
        assert secret_store.load() == "schedule-pw-1"
        assert secret_store.binding()["policy_generation"] == (
            old_schedule.policy_generation
        )

        original_save = ctx.schedule_store.save

        def fail_save(*_args, **_kwargs):
            raise OSError("isolated schedule save fault")

        ctx.schedule_store.save = fail_save  # type: ignore[method-assign]
        try:
            with pytest.raises(mh.MaintenanceHostError) as failed:
                ctx.host.set_backup_schedule(
                    {
                        "enabled": True,
                        "destination": "webdav",
                        "local_time": "18:00",
                        "interval_hours": 6,
                        "encrypted": True,
                        "password": "schedule-pw-2",
                    }
                )
        finally:
            ctx.schedule_store.save = original_save  # type: ignore[method-assign]
        assert failed.value.code == "BACKUP_SCHEDULE_WRITE_FAILED"
        after = ctx.schedule_store.load()
        assert after.revision == old_schedule.revision
        assert after.policy_generation == old_schedule.policy_generation
        assert secret_store.load() == "schedule-pw-2"
        assert secret_store.binding()["policy_generation"] != (
            after.policy_generation
        )
        ledger_before = ctx.ledger.path.read_bytes()
    finally:
        ctx.host.retire()

    def start_cold():
        host = mh.MaintenanceHost(
            backup_service=ctx.backup,
            restore_core=None,
            webdav_store=ctx.store,
            webdav_client_factory=lambda _endpoint: ctx.client,
            webdav_work_root=tmp_path / "host" / "webdav-work",
            schedule_store=ctx.schedule_store,
            schedule_secret_store=bss.ScheduleSecretStore(ctx.cred_root),
            continuity_store=cs.ContinuityStore(ctx.cred_root),
            webdav_relation_decider=_safe_webdav_relation,
        )
        host.webdav_list_versions()
        calls = []

        def capture(**kwargs):
            calls.append(kwargs)
            return {
                "request_id": kwargs["request_id"],
                "operation_id": "captured-" + str(len(calls)),
                "generation": len(calls),
            }

        host.start_webdav_backup = capture  # type: ignore[method-assign]
        return host, calls

    cold, calls = start_cold()
    try:
        assert (
            cold.get_backup_schedule()["schedule"]["password_available"]
            is False
        )
        assert cold._run_schedule_tick(
            now=datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)
        ) is None
        assert calls == []
        assert ctx.client.uploads == []
        loaded = ctx.schedule_store.load()
        assert loaded.revision == after.revision
        assert loaded.policy_generation == after.policy_generation
        assert loaded.failure_count == 0
        assert ctx.ledger.path.read_bytes() == ledger_before
    finally:
        cold.retire()

    recovered, calls = start_cold()
    try:
        fixed = recovered.set_backup_schedule(
            {
                "enabled": True,
                "destination": "webdav",
                "local_time": "18:00",
                "interval_hours": 6,
                "encrypted": True,
                "password": "schedule-pw-3",
            }
        )
        assert fixed["ok"] is True
        fixed_schedule = ctx.schedule_store.load()
        assert fixed_schedule.revision == after.revision + 1
        assert fixed_schedule.policy_generation != after.policy_generation
        secret_after = bss.ScheduleSecretStore(ctx.cred_root)
        assert secret_after.load() == "schedule-pw-3"
        assert secret_after.binding()["policy_generation"] == (
            fixed_schedule.policy_generation
        )
        recovered.webdav_list_versions()
        plan = recovered._run_schedule_tick(
            now=datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)
        )
        assert plan is not None
        assert len(calls) == 1
        assert calls[0]["password"] == "schedule-pw-3"
    finally:
        recovered.retire()

    # Legacy secret files without policy binding remain compatible.
    legacy = _host(tmp_path / "legacy", n=7)
    legacy_secret = bss.ScheduleSecretStore(legacy.cred_root)
    legacy.host.schedule_secret_store = legacy_secret
    try:
        legacy_secret.save("legacy-pw")
        legacy.schedule_store.save(
            bc.BackupSchedule(
                enabled=True,
                destination="webdav",
                revision=3,
                encrypted=True,
                interval_hours=6,
                policy_generation="legacy-policy",
            )
        )
        legacy_calls = []

        def capture_legacy(**kwargs):
            legacy_calls.append(kwargs)
            return {
                "request_id": kwargs["request_id"],
                "operation_id": "legacy-op",
                "generation": 1,
            }

        legacy.host.start_webdav_backup = capture_legacy  # type: ignore[method-assign]
        legacy.host.webdav_list_versions()
        assert legacy.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)
        ) is not None
        assert len(legacy_calls) == 1
        assert legacy_calls[0]["password"] == "legacy-pw"
    finally:
        legacy.host.retire()

    # Interrupted plaintext switch clears the secret before schedule save;
    # old encrypted schedule must not run with missing material, and a
    # successful plaintext save recovers.
    cleared = _host(tmp_path / "cleared", n=7)
    cleared_secret = bss.ScheduleSecretStore(cleared.cred_root)
    cleared.host.schedule_secret_store = cleared_secret
    try:
        cleared.host.set_backup_schedule(
            {
                "enabled": True,
                "destination": "webdav",
                "local_time": "18:00",
                "interval_hours": 6,
                "encrypted": True,
                "password": "clear-pw",
            }
        )
        original_save = cleared.schedule_store.save

        def fail_clear_save(*_args, **_kwargs):
            raise OSError("isolated clear schedule fault")

        cleared.schedule_store.save = fail_clear_save  # type: ignore[method-assign]
        try:
            with pytest.raises(mh.MaintenanceHostError):
                cleared.host.set_backup_schedule(
                    {
                        "enabled": True,
                        "destination": "webdav",
                        "local_time": "18:00",
                        "interval_hours": 6,
                        "encrypted": False,
                        "explicit_plaintext": True,
                    }
                )
        finally:
            cleared.schedule_store.save = original_save  # type: ignore[method-assign]
        assert not cleared_secret.secret_path.exists()
        cleared_recovery_calls = []

        def capture_cleared(**kwargs):
            cleared_recovery_calls.append(kwargs)
            return {
                "request_id": kwargs["request_id"],
                "operation_id": "cleared-op",
                "generation": 1,
            }

        cold_cleared = mh.MaintenanceHost(
            backup_service=cleared.backup,
            restore_core=None,
            webdav_store=cleared.store,
            webdav_client_factory=lambda _endpoint: cleared.client,
            webdav_work_root=tmp_path / "cleared" / "webdav-work",
            schedule_store=cleared.schedule_store,
            schedule_secret_store=bss.ScheduleSecretStore(cleared.cred_root),
            continuity_store=cs.ContinuityStore(cleared.cred_root),
            webdav_relation_decider=_safe_webdav_relation,
        )
        cold_cleared.webdav_list_versions()
        try:
            cold_cleared.start_webdav_backup = capture_cleared  # type: ignore[method-assign]
            assert cold_cleared._run_schedule_tick(
                now=datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)
            ) is None
            assert cleared_recovery_calls == []
            saved = cold_cleared.set_backup_schedule(
                {
                    "enabled": True,
                    "destination": "webdav",
                    "local_time": "18:00",
                    "interval_hours": 6,
                    "encrypted": False,
                    "explicit_plaintext": True,
                }
            )
            assert saved["ok"] is True
            cold_cleared.webdav_list_versions()
            assert cold_cleared._run_schedule_tick(
                now=datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)
            ) is not None
            assert len(cleared_recovery_calls) == 1
            assert cleared_recovery_calls[0]["password"] is None
            assert cleared_recovery_calls[0]["explicit_plaintext"] is True
        finally:
            cold_cleared.retire()
    finally:
        cleared.host.retire()


def test_status_fail_safe_during_target_archive_resource_uncertainty(
    tmp_path, memory_dpapi, monkeypatch
):
    ctx = _host(tmp_path / "status", n=7, proof_kind="sha256")
    try:
        ctx.host.start_webdav_backup(
            request_id="status-seed", password="pw", explicit_plaintext=False
        )
        assert _wait_phase(
            ctx.host, "status-seed", {"completed", "error"}
        )["phase"] == "completed"
        baseline = ctx.host.continuity_status()
        assert baseline["covered_change_seq"] == 7
        assert baseline["state"] == "covered"
        upload_at = baseline["confirmed_upload_at"]
        ledger_before = ctx.ledger.path.read_bytes()
        state_before = ctx.ledger.load()
        device = state_before["device_id"]
        generation = state_before["generation"]
        uploads_before = len(ctx.client.uploads)
        ensure_before = ctx.client.ensure_calls

        real_load = ctx.store.load
        monkeypatch.setattr(
            ctx.store,
            "load",
            lambda: (_ for _ in ()).throw(OSError("synthetic unreadable")),
        )
        status = ctx.host.continuity_status()
        assert status["state"] != "covered"
        assert status["covered_change_seq"] is None
        assert status["upload_unknown"] is True
        assert status["confirmed_upload_at"] == upload_at
        assert status["reasons"] == ["CONTINUITY_TARGET_UNVERIFIED"]
        monkeypatch.setattr(ctx.store, "load", real_load)
        assert ctx.host.continuity_status()["covered_change_seq"] == 7

        real_store = ctx.host.webdav_store
        ctx.host.webdav_store = None
        status = ctx.host.continuity_status()
        assert status["state"] == "unconfigured"
        assert status["covered_change_seq"] is None
        ctx.host.webdav_store = real_store
        assert ctx.host.continuity_status()["covered_change_seq"] == 7

        with monkeypatch.context() as patch:
            patch.setattr(ctx.host, "_read_archive_identity", lambda: None)
            status = ctx.host.continuity_status()
            assert status["state"] == "unknown"
            assert status["covered_change_seq"] is None
            assert status["local_change_seq"] is None
            assert status["upload_unknown"] is True
            assert status["reasons"] == ["CONTINUITY_ARCHIVE_UNVERIFIED"]
        assert ctx.host.continuity_status()["covered_change_seq"] == 7

        _set_n(ctx.db_path, 6)
        status = ctx.host.continuity_status()
        assert status["state"] == "unknown"
        assert status["covered_change_seq"] is None
        assert status["reasons"] == ["COVERAGE_AHEAD_OF_LOCAL"]
        _set_n(ctx.db_path, 7)
        assert ctx.host.continuity_status()["covered_change_seq"] == 7

        with monkeypatch.context() as patch:
            patch.setattr(
                ctx.host,
                "_validate_archive_resources",
                lambda _db: "CONTINUITY_ARCHIVE_UNVERIFIED",
            )
            status = ctx.host.continuity_status()
            assert status["state"] == "unknown"
            assert status["covered_change_seq"] is None
            assert status["upload_unknown"] is True
            assert status["confirmed_upload_at"] == upload_at
            assert status["reasons"] == ["CONTINUITY_ARCHIVE_UNVERIFIED"]
        assert ctx.host.continuity_status()["covered_change_seq"] == 7

        ctx.store.clear()
        status = ctx.host.continuity_status()
        assert status["state"] == "unconfigured"
        assert status["covered_change_seq"] is None

        assert ctx.ledger.path.read_bytes() == ledger_before
        assert ctx.ledger.load()["device_id"] == device
        assert ctx.ledger.load()["generation"] == generation
        assert len(ctx.client.uploads) == uploads_before
        assert ctx.client.ensure_calls == ensure_before
    finally:
        ctx.host.retire()


def test_archive_resource_check_detects_missing_and_corrupt_files(
    tmp_path, memory_dpapi, monkeypatch
):
    from app.local import backup_validate

    ctx = _host(tmp_path / "resources", n=7)
    try:
        original = b"a" * 64
        digest = hashlib.sha256(original).hexdigest()
        connection = sqlite3.connect(ctx.db_path)
        try:
            connection.execute(
                "CREATE TABLE alembic_version (version_num TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO alembic_version (version_num) VALUES ('0031')"
            )
            connection.execute(
                "CREATE TABLE local_observation_assets ("
                "relative_path TEXT, observation_id TEXT, id TEXT, "
                "content_hash TEXT, mime_type TEXT, width INTEGER, "
                "height INTEGER, orientation INTEGER, byte_size INTEGER)"
            )
            connection.execute(
                "INSERT INTO local_observation_assets VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    "observations/assets/obs1/asset1.png",
                    "obs1",
                    "asset1",
                    digest,
                    "image/png",
                    1,
                    1,
                    1,
                    len(original),
                ),
            )
            connection.commit()
        finally:
            connection.close()
        data_root = tmp_path / "resources" / "data"
        asset_path = (
            data_root / "observations" / "assets" / "obs1" / "asset1.png"
        )
        asset_path.parent.mkdir(parents=True)
        asset_path.write_bytes(original)
        ctx.backup.runtime.data_dir = data_root
        monkeypatch.setattr(
            backup_validate, "_logical_checks", lambda _connection: None
        )
        assert ctx.host._validate_archive_resources(ctx.db_path) is None
        asset_path.unlink()
        assert (
            ctx.host._validate_archive_resources(ctx.db_path)
            == "CONTINUITY_ARCHIVE_UNVERIFIED"
        )
        asset_path.write_bytes(b"b" * len(original))
        assert (
            ctx.host._validate_archive_resources(ctx.db_path)
            == "CONTINUITY_ARCHIVE_UNVERIFIED"
        )
        asset_path.write_bytes(original)
        assert ctx.host._validate_archive_resources(ctx.db_path) is None
    finally:
        ctx.host.retire()


def test_missing_and_corrupt_ledger_status_is_read_only(tmp_path, memory_dpapi):
    ctx = _host(tmp_path / "ledger-files", n=7)
    try:
        ctx.host.start_webdav_backup(
            request_id="ledger-files-seed",
            password="pw",
            explicit_plaintext=False,
        )
        assert _wait_phase(
            ctx.host, "ledger-files-seed", {"completed", "error"}
        )["phase"] == "completed"
        original = ctx.ledger.path.read_bytes()
        parked = ctx.ledger.path.with_name("continuity.parked.json")
        ctx.ledger.path.rename(parked)
        try:
            missing = ctx.host.continuity_status()
            assert missing["covered_change_seq"] is None
            assert missing["state"] != "covered"
            assert missing["reasons"] == ["CONTINUITY_LEDGER_MISSING"]
            assert not ctx.ledger.path.exists()
        finally:
            parked.rename(ctx.ledger.path)
        assert ctx.host.continuity_status()["covered_change_seq"] == 7
        ctx.ledger.path.write_bytes(b"{broken-ledger")
        corrupt = ctx.host.continuity_status()
        assert corrupt["state"] == "ledger_corrupt"
        assert corrupt["covered_change_seq"] is None
        assert corrupt["upload_unknown"] is True
        assert corrupt["reasons"] == ["CONTINUITY_LEDGER_CORRUPT"]
        ctx.ledger.path.write_bytes(original)
        assert ctx.host.continuity_status()["covered_change_seq"] == 7
    finally:
        ctx.host.retire()


def test_ledger_strict_upload_state_pending_reconcile_supersede_and_bounds(
    tmp_path,
):
    cred_root = tmp_path / "cred"
    ledger = cs.ContinuityStore(cred_root)
    ledger.sync_archive(LINEAGE, observed_n=8)
    target = cs.target_key(
        "webdav", "https://dav.example/backup/", "teacher"
    )
    config = "c" * 32
    ledger.mark_config_pending(
        "webdav", old_generation=None, new_generation=config, target=target
    )
    ledger.complete_config_transition(
        "webdav", new_generation=config, target=target
    )

    with pytest.raises(cs.ContinuityStoreError):
        ledger.begin_operation(
            "bad-trigger",
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="scheduled",
            plan_revision=None,
        )
    with pytest.raises(cs.ContinuityStoreError):
        ledger.begin_operation(
            "bad-manual",
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="manual",
            plan_revision=3,
        )

    def make_op(op_id, *, n=8):
        snapshot = (op_id + "0" * 32)[:32]
        name = (
            "kgm-backup-20261231T120000Z-" + snapshot + ".kgmbackup"
        )
        payload = ("synthetic/" + op_id + "/" + str(n)).encode()
        sha = hashlib.sha256(payload).hexdigest()
        ledger.begin_operation(
            op_id,
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="manual",
        )
        ledger.freeze_operation(
            op_id,
            snapshot_id=snapshot,
            n=n,
            package_sha256=sha,
            package_size=len(payload),
            target_name=name,
            lineage_id=LINEAGE,
        )
        return {
            "name": name,
            "sha": sha,
            "size": len(payload),
        }

    op1 = make_op("op1", n=7)
    unsent = ledger.record_upload_proof(
        "op1",
        remote_name=op1["name"],
        remote_size=op1["size"],
        remote_sha256=op1["sha"],
    )
    assert unsent["state"] == "unsent"
    assert ledger.load()["operations"]["op1"]["stage"] == "frozen"
    ledger.mark_uploading(
        "op1",
        package_sha256=op1["sha"],
        package_size=op1["size"],
        target_name=op1["name"],
    )
    confirmed = ledger.record_upload_proof(
        "op1",
        remote_name=op1["name"],
        remote_size=op1["size"],
        remote_sha256=op1["sha"],
    )
    assert confirmed["state"] == "confirmed"
    assert confirmed["k"] == 7
    stamp = confirmed["confirmed_at"]
    late_cancel = ledger.record_operation_failure(
        "op1", code="CANCELED", canceled=True
    )
    assert late_cancel["state"] == "confirmed"
    late_failure = ledger.record_operation_failure(
        "op1", code="LATE_FAILURE"
    )
    assert late_failure["state"] == "confirmed"
    duplicate = ledger.record_upload_proof(
        "op1",
        remote_name=op1["name"],
        remote_size=op1["size"],
        remote_sha256=op1["sha"],
    )
    assert duplicate["duplicate"] is True
    assert duplicate["confirmed_at"] == stamp
    assert ledger.load()["operations"]["op1"]["stage"] == "confirmed"

    targets = [
        {"kind": "webdav", "target": target, "config_generation": config}
    ]
    op2 = make_op("op2", n=8)
    ledger.mark_uploading(
        "op2",
        package_sha256=op2["sha"],
        package_size=op2["size"],
        target_name=op2["name"],
    )
    ledger.record_upload_unproven("op2", reason_code="TIMEOUT")
    status = ledger.status(current_n=8, targets=targets)
    assert status["upload_unknown"] is True
    assert status["covered_change_seq"] == 7
    reconciled = ledger.record_upload_proof(
        "op2",
        remote_name=op2["name"],
        remote_size=op2["size"],
        remote_sha256=op2["sha"],
    )
    assert reconciled["state"] == "confirmed"
    assert reconciled["k"] == 8
    status = ledger.status(current_n=8, targets=targets)
    assert status["state"] == "covered"
    assert status["covered_change_seq"] == 8
    assert status["upload_unknown"] is False

    op3 = make_op("op3", n=8)
    ledger.mark_uploading(
        "op3",
        package_sha256=op3["sha"],
        package_size=op3["size"],
        target_name=op3["name"],
    )
    ledger.record_upload_unproven("op3", reason_code="TIMEOUT")
    op4 = make_op("op4", n=8)
    ledger.mark_uploading(
        "op4",
        package_sha256=op4["sha"],
        package_size=op4["size"],
        target_name=op4["name"],
    )
    ledger.record_upload_proof(
        "op4",
        remote_name=op4["name"],
        remote_size=op4["size"],
        remote_sha256=op4["sha"],
    )
    state = ledger.load()
    assert state["operations"]["op3"]["stage"] == "superseded"
    assert state["operations"]["op3"]["superseded_by"] == "op4"
    status = ledger.status(current_n=8, targets=targets)
    assert status["state"] == "covered"
    assert status["upload_unknown"] is False

    op5 = make_op("op5", n=8)
    ledger.mark_uploading(
        "op5",
        package_sha256=op5["sha"],
        package_size=op5["size"],
        target_name=op5["name"],
    )
    ledger.record_upload_unproven("op5", reason_code="TIMEOUT")
    op6 = make_op("op6", n=8)
    ledger.mark_uploading(
        "op6",
        package_sha256=op6["sha"],
        package_size=op6["size"],
        target_name=op6["name"],
    )
    ledger.record_upload_proof(
        "op6",
        remote_name=op6["name"],
        remote_size=op6["size"],
        remote_sha256=op6["sha"],
        active_operation_ids={"op5"},
    )
    assert ledger.load()["operations"]["op5"]["stage"] == "pending_result"
    assert ledger.status(current_n=8, targets=targets)["upload_unknown"] is True
    ledger.record_upload_proof(
        "op5",
        remote_name=op5["name"],
        remote_size=op5["size"],
        remote_sha256=op5["sha"],
    )
    status = ledger.status(current_n=8, targets=targets)
    assert status["state"] == "covered"
    assert status["upload_unknown"] is False

    op7 = make_op("op7", n=8)
    ledger.mark_uploading(
        "op7",
        package_sha256=op7["sha"],
        package_size=op7["size"],
        target_name=op7["name"],
    )
    bad = ledger.record_upload_proof(
        "op7",
        remote_name="wrong.kgmbackup",
        remote_size=op7["size"],
        remote_sha256=op7["sha"],
    )
    assert bad["state"] == "pending"
    assert ledger.load()["operations"]["op7"]["stage"] == "pending_result"

    op8 = make_op("op8", n=8)
    ledger.mark_uploading(
        "op8",
        package_sha256=op8["sha"],
        package_size=op8["size"],
        target_name=op8["name"],
    )
    new_config = "d" * 32
    ledger.mark_config_pending(
        "webdav",
        old_generation=config,
        new_generation=new_config,
        target=target,
    )
    ledger.complete_config_transition(
        "webdav", new_generation=new_config, target=target
    )
    stale = ledger.record_upload_proof(
        "op8",
        remote_name=op8["name"],
        remote_size=op8["size"],
        remote_sha256=op8["sha"],
    )
    assert stale["state"] == "stale"
    assert stale["scope_current"] is False
    assert ledger.load()["operations"]["op8"]["stage"] == "stale"
    new_targets = [
        {
            "kind": "webdav",
            "target": target,
            "config_generation": new_config,
        }
    ]
    assert (
        ledger.status(current_n=8, targets=new_targets)["covered_change_seq"]
        is None
    )

    preview_state = {
        "generation": "g",
        "profile_id": "f",
        "operations": {
            f"o{i}": {
                "stage": "confirmed",
                "updated_at": f"2026-01-01T00:{i:02d}:00Z",
            }
            for i in range(30)
        },
        "scopes": {},
    }
    preview_state["operations"]["active"] = {
        "stage": "pending_result",
        "updated_at": "2025-01-01T00:00:00Z",
    }
    cs._prune_state(  # noqa: SLF001
        preview_state,
        max_operations=10,
        max_scopes=10,
    )
    assert len(preview_state["operations"]) <= 10
    assert "active" in preview_state["operations"]
    assert "o29" in preview_state["operations"]
    assert "o0" not in preview_state["operations"]


def test_written_ledger_stays_bounded_with_unresolved_operations(tmp_path):
    ledger = cs.ContinuityStore(tmp_path / "cred")
    ledger.sync_archive(LINEAGE, observed_n=9)
    target = cs.target_key(
        "webdav", "https://dav.example/backup/", "teacher"
    )
    config = "e" * 32
    ledger.mark_config_pending(
        "webdav", old_generation=None, new_generation=config, target=target
    )
    ledger.complete_config_transition(
        "webdav", new_generation=config, target=target
    )

    pending_id = "pending-kept"
    pending_snapshot = hashlib.sha256(pending_id.encode()).hexdigest()[:32]
    pending_payload = b"pending-unresolved-package"
    pending_sha = hashlib.sha256(pending_payload).hexdigest()
    pending_name = (
        "kgm-backup-20261231T120000Z-" + pending_snapshot + ".kgmbackup"
    )
    ledger.begin_operation(
        pending_id,
        kind="backup",
        category="webdav",
        target=target,
        config_generation=config,
        trigger="manual",
    )
    ledger.freeze_operation(
        pending_id,
        snapshot_id=pending_snapshot,
        n=9,
        package_sha256=pending_sha,
        package_size=len(pending_payload),
        target_name=pending_name,
        lineage_id=LINEAGE,
    )
    ledger.mark_uploading(
        pending_id,
        package_sha256=pending_sha,
        package_size=len(pending_payload),
        target_name=pending_name,
    )
    ledger.record_upload_unproven(pending_id, reason_code="TIMEOUT")

    for index in range(cs.MAX_OPERATIONS + 8):
        op_id = f"bounded-{index}"
        snapshot = hashlib.sha256(op_id.encode()).hexdigest()[:32]
        name = "kgm-backup-20261231T120000Z-" + snapshot + ".kgmbackup"
        ledger.begin_operation(
            op_id,
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="manual",
        )
        ledger.freeze_operation(
            op_id,
            snapshot_id=snapshot,
            n=8,
            package_sha256=hashlib.sha256(op_id.encode()).hexdigest(),
            package_size=1,
            target_name=name,
            lineage_id=LINEAGE,
        )
        ledger.mark_uploading(
            op_id,
            package_sha256=hashlib.sha256(op_id.encode()).hexdigest(),
            package_size=1,
            target_name=name,
        )
        ledger.record_upload_proof(
            op_id,
            remote_name=name,
            remote_size=1,
            remote_sha256=hashlib.sha256(op_id.encode()).hexdigest(),
        )
    state = ledger.load()
    assert len(state["operations"]) <= cs.MAX_OPERATIONS
    assert pending_id in state["operations"]
    assert state["operations"][pending_id]["stage"] == "pending_result"
    assert ledger.path.stat().st_size <= cs.MAX_LEDGER_BYTES
    targets = [
        {"kind": "webdav", "target": target, "config_generation": config}
    ]
    unresolved = ledger.status(current_n=9, targets=targets)
    assert unresolved["upload_unknown"] is True
    assert unresolved["covered_change_seq"] == 8

    # The original pending operation is still reconcilable by a real complete
    # proof; repeating the same proof is idempotent.
    reconciled = ledger.record_upload_proof(
        pending_id,
        remote_name=pending_name,
        remote_size=len(pending_payload),
        remote_sha256=pending_sha,
    )
    assert reconciled["state"] == "confirmed"
    assert reconciled["updated_k"] is True
    assert reconciled["k"] == 9
    stamp = reconciled["confirmed_at"]
    entry = ledger.load()["operations"][pending_id]
    assert entry["stage"] == "confirmed"
    assert entry["confirmed_at"] == stamp
    duplicate = ledger.record_upload_proof(
        pending_id,
        remote_name=pending_name,
        remote_size=len(pending_payload),
        remote_sha256=pending_sha,
    )
    assert duplicate["duplicate"] is True
    assert duplicate["updated_k"] is False
    assert duplicate["confirmed_at"] == stamp
    after = ledger.load()
    assert after["operations"][pending_id]["stage"] == "confirmed"
    assert after["operations"][pending_id]["confirmed_at"] == stamp
    assert len(after["operations"]) <= cs.MAX_OPERATIONS
    resolved = ledger.status(current_n=9, targets=targets)
    assert resolved["covered_change_seq"] == 9
    assert resolved["upload_unknown"] is False
    assert resolved["state"] == "covered"


def test_writefail_after_verified_upload_settles_plan_and_rereads_commit(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "writefail", n=7, schedule=_webdav_schedule())
    try:
        ctx.ledger.record_upload_proof = (  # type: ignore[method-assign]
            lambda *_a, **_k: (_ for _ in ()).throw(
                OSError("isolated proof write fault")
            )
        )
        plan = ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        assert plan == {"mode": "full", "reason": "first"}
        op = _scheduled_ops(ctx.host)[0]
        finished = _wait_phase(ctx.host, op["request_id"], {"completed", "error"})
        assert finished["phase"] == "completed"
        assert finished["error"] is None
        loaded = _wait_until(
            lambda: ctx.schedule_store.load().last_success_name
            and ctx.schedule_store.load(),
            label="writefail plan success",
        )
        assert loaded.last_success_name == ctx.client.uploads[0]["name"]
        assert loaded.failure_count == 0
        assert loaded.retry_after_at is None
        assert loaded.last_error is None
        assert ctx.ledger.load()["plan_success"]["name"] == loaded.last_success_name
        entry = ctx.ledger.load()["operations"][op["operation_id"]]
        assert entry["stage"] == "pending_result"
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
        assert status["upload_unknown"] is True
        assert len(ctx.client.uploads) == 1
    finally:
        ctx.host.retire()

    ctx = _host(tmp_path / "commit-err", n=7, schedule=_webdav_schedule())
    try:
        original = ctx.ledger.record_upload_proof

        def commit_then_raise(*args, **kwargs):
            result = original(*args, **kwargs)
            assert result["state"] == "confirmed"
            raise OSError("response lost after durable commit")

        ctx.ledger.record_upload_proof = commit_then_raise  # type: ignore[method-assign]
        ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        op = _scheduled_ops(ctx.host)[0]
        finished = _wait_phase(ctx.host, op["request_id"], {"completed", "error"})
        assert finished["phase"] == "completed"
        assert finished["error"] is None
        loaded = _wait_until(
            lambda: ctx.schedule_store.load().last_success_name
            and ctx.schedule_store.load(),
            label="commit-error plan success",
        )
        assert loaded.last_success_name == ctx.client.uploads[0]["name"]
        assert loaded.failure_count == 0
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] == 7
        assert status["upload_unknown"] is False
        assert status["state"] == "covered"
        entry = ctx.ledger.load()["operations"][op["operation_id"]]
        assert entry["stage"] == "confirmed"
        assert len(ctx.client.uploads) == 1
        assert _scheduled_ops(ctx.host)[0]["_schedule_settled"] is True
    finally:
        ctx.host.retire()


def test_config_rotation_before_proof_persist_rejects_old_operation(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "late-config", n=7, schedule=_webdav_schedule())
    try:
        old_endpoint = ctx.store.load()
        target = cs.target_key(
            "webdav", old_endpoint.url, old_endpoint.username
        )
        entered = threading.Event()
        release = threading.Event()
        original = ctx.ledger.record_upload_proof

        def gated(*args, **kwargs):
            entered.set()
            assert release.wait(10.0)
            return original(*args, **kwargs)

        ctx.ledger.record_upload_proof = gated  # type: ignore[method-assign]
        ctx.host._run_schedule_tick(
            now=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        )
        op = _scheduled_ops(ctx.host)[0]
        assert entered.wait(10.0)
        new_generation = "f" * 32
        ctx.ledger.mark_config_pending(
            "webdav",
            old_generation=old_endpoint.config_generation,
            new_generation=new_generation,
            target=target,
        )
        ctx.store.save(
            url=old_endpoint.url,
            username=old_endpoint.username,
            password=old_endpoint.password,
            config_generation=new_generation,
        )
        ctx.ledger.complete_config_transition(
            "webdav", new_generation=new_generation, target=target
        )
        release.set()
        finished = _wait_phase(ctx.host, op["request_id"], {"completed", "error"})
        assert finished["phase"] == "error"
        assert finished["error"]["code"] == "CONTINUITY_SCOPE_CHANGED"
        entry = ctx.ledger.load()["operations"][op["operation_id"]]
        assert entry["stage"] == "stale"
        assert entry.get("confirmed_at") is None
        loaded = ctx.schedule_store.load()
        assert loaded.last_success_name is None
        assert loaded.failure_count == 0
        assert loaded.revision == 17
        status = ctx.host.continuity_status()
        assert status["covered_change_seq"] is None
        assert len(ctx.client.uploads) == 1
    finally:
        ctx.host.retire()


def test_unavailable_ledger_blocks_remote_send_but_allows_local_backup(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "unavailable", n=7)
    sentinel = cs.UnavailableContinuityStore(ctx.cred_root)
    host = mh.MaintenanceHost(
        backup_service=ctx.backup,
        restore_core=None,
        webdav_store=ctx.store,
        webdav_client_factory=lambda _endpoint: ctx.client,
        webdav_work_root=tmp_path / "unavailable" / "webdav-work",
        schedule_store=ctx.schedule_store,
        continuity_store=sentinel,
    )
    try:
        with pytest.raises(mh.MaintenanceHostError) as blocked:
            host.start_webdav_backup(
                request_id="unavailable-remote",
                password="pw",
                explicit_plaintext=False,
            )
        assert blocked.value.code == "CONTINUITY_LEDGER_UNAVAILABLE"
        assert ctx.backup.calls == 0
        assert ctx.client.uploads == []
        local_pkg = tmp_path / "unavailable" / "local-out" / (
            "kgm-backup-20261231T120000Z-" + "9" * 32 + ".kgmbackup"
        )
        target = host.register_target(local_pkg, local_pkg.name)
        host.start_backup(
            request_id="unavailable-local",
            target_id=target["target_id"],
            password="pw",
            explicit_plaintext=False,
        )
        outcome = _wait_phase(
            host, "unavailable-local", {"completed", "error"}
        )
        assert outcome["phase"] == "completed"
        assert local_pkg.is_file()
        assert ctx.client.uploads == []
        status = host.continuity_status()
        assert status["state"] == "ledger_unavailable"
        assert status["covered_change_seq"] is None
        assert status["upload_unknown"] is True
    finally:
        host.retire()


def test_corrupt_ledger_blocks_remote_but_manual_local_backup_still_works(
    tmp_path, memory_dpapi
):
    ctx = _host(tmp_path / "corrupt", n=7)
    ctx.ledger.path.write_bytes(b"{corrupt-ledger")  # type: ignore[union-attr]
    host = mh.MaintenanceHost(
        backup_service=ctx.backup,
        restore_core=None,
        webdav_store=ctx.store,
        webdav_client_factory=lambda _endpoint: ctx.client,
        webdav_work_root=tmp_path / "corrupt" / "webdav-work",
        schedule_store=ctx.schedule_store,
        continuity_store=cs.ContinuityStore(ctx.cred_root),
    )
    try:
        with pytest.raises(mh.MaintenanceHostError) as blocked:
            host.start_webdav_backup(
                request_id="corrupt-remote",
                password="pw",
                explicit_plaintext=False,
            )
        assert blocked.value.code.startswith("CONTINUITY_LEDGER")
        assert ctx.backup.calls == 0
        assert ctx.client.uploads == []
        local_pkg = tmp_path / "corrupt" / "local-out" / (
            "kgm-backup-20261231T120000Z-" + "8" * 32 + ".kgmbackup"
        )
        target = host.register_target(local_pkg, local_pkg.name)
        host.start_backup(
            request_id="corrupt-local",
            target_id=target["target_id"],
            password="pw",
            explicit_plaintext=False,
        )
        outcome = _wait_phase(
            host, "corrupt-local", {"completed", "error"}
        )
        assert outcome["phase"] == "completed"
        assert local_pkg.is_file()
        assert ctx.client.uploads == []
        status = host.continuity_status()
        assert status["state"] == "ledger_corrupt"
        assert status["covered_change_seq"] is None
    finally:
        host.retire()


def test_status_never_falls_back_to_nextcloud_when_webdav_unavailable(
    tmp_path, memory_dpapi, monkeypatch
):
    ctx = _host(tmp_path / "dual-target", n=7)
    try:
        nc_store = wc.NextcloudCredentialStore(ctx.cred_root)
        nc_store.save(
            url="https://cloud.example/remote.php/dav/files/teacher/",
            username="teacher",
            password="secret",
        )
        nc_endpoint = nc_store.load()
        nc_target = cs.target_key(
            "nextcloud", nc_endpoint.url, nc_endpoint.username
        )
        ctx.ledger.mark_config_pending(
            "nextcloud",
            old_generation=None,
            new_generation=nc_endpoint.config_generation,
            target=nc_target,
        )
        ctx.ledger.complete_config_transition(
            "nextcloud",
            new_generation=nc_endpoint.config_generation,
            target=nc_target,
        )
        nc_snapshot = hashlib.sha256(b"nextcloud-only").hexdigest()[:32]
        nc_payload = b"nextcloud-only-package"
        nc_sha = hashlib.sha256(nc_payload).hexdigest()
        nc_name = (
            "kgm-backup-20261231T120000Z-" + nc_snapshot + ".kgmbackup"
        )
        nc_op = "nextcloud-only-op"
        ctx.ledger.begin_operation(
            nc_op,
            kind="backup",
            category="nextcloud",
            target=nc_target,
            config_generation=nc_endpoint.config_generation,
            trigger="manual",
        )
        ctx.ledger.freeze_operation(
            nc_op,
            snapshot_id=nc_snapshot,
            n=7,
            package_sha256=nc_sha,
            package_size=len(nc_payload),
            target_name=nc_name,
            lineage_id=LINEAGE,
        )
        ctx.ledger.mark_uploading(
            nc_op,
            package_sha256=nc_sha,
            package_size=len(nc_payload),
            target_name=nc_name,
        )
        proof = ctx.ledger.record_upload_proof(
            nc_op,
            remote_name=nc_name,
            remote_size=len(nc_payload),
            remote_sha256=nc_sha,
        )
        assert proof["updated_k"] is True
        ctx.host.nextcloud_store = nc_store

        # With a valid WebDAV store but no WebDAV coverage, Nextcloud proof
        # must not appear as WebDAV coverage or history.
        both = ctx.host.continuity_status()
        assert both["state"] == "uncovered"
        assert both["covered_change_seq"] is None
        assert both["confirmed_upload_at"] is None
        assert both["adopted_at"] is None
        assert both["has_unuploaded_changes"] is True

        # Simulate d1_main WebDAV store construction failure/removal while an
        # optional Nextcloud store and plan remain available.
        real_webdav_store = ctx.host.webdav_store
        ctx.host.webdav_store = None
        monkeypatch.setattr(
            nc_store,
            "load",
            lambda: (_ for _ in ()).throw(
                AssertionError("Nextcloud credential must not be read")
            ),
        )
        monkeypatch.setattr(
            nc_store,
            "metadata",
            lambda: (_ for _ in ()).throw(
                AssertionError("Nextcloud metadata must not be read")
            ),
        )
        status = ctx.host.continuity_status()
        assert status["state"] == "unconfigured"
        assert status["covered_change_seq"] is None
        assert status["has_unuploaded_changes"] is True
        assert status["upload_unknown"] is False
        assert status["uploading"] is False
        assert status["confirmed_upload_at"] is None
        assert status["adopted_at"] is None
        assert status["last_plan_success_at"] is None
        assert status["reasons"] == ["CONTINUITY_TARGET_UNCONFIGURED"]
        ledger_state = ctx.ledger.load()
        nextcloud_scopes = [
            scope
            for scope in ledger_state["scopes"].values()
            if scope.get("target_kind") == "nextcloud"
            and scope.get("coverage", {}).get("k") == 7
        ]
        assert len(nextcloud_scopes) == 1

        ctx.host.webdav_store = real_webdav_store
        restored = ctx.host.continuity_status()
        assert restored["state"] == "uncovered"
        assert restored["covered_change_seq"] is None
        assert restored["confirmed_upload_at"] is None
    finally:
        ctx.host.retire()
