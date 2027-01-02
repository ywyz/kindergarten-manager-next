"""WD4 G2-A status projection and host evidence tests (synthetic only)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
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
TARGET_NAME_SENTINEL = "SENTINEL_TARGET_ACCOUNT_PATH"
DEVICE_SENTINEL = "SENTINEL_DEVICE_ID"
GENERATION_SENTINEL = "SENTINEL_GENERATION"
ERROR_SENTINEL = "SENTINEL_RAW_ERROR"


@pytest.fixture()
def memory_dpapi(monkeypatch):
    vault: dict[bytes, bytes] = {}

    def protect(plaintext: bytes, *_args, **_kwargs) -> bytes:
        token = b"wd4-dpapi-" + os.urandom(24)
        vault[token] = bytes(plaintext)
        return token

    def unprotect(token: bytes, *_args, **_kwargs) -> bytes:
        return vault[bytes(token)]

    monkeypatch.setattr(credentials, "_dpapi_protect", protect)
    monkeypatch.setattr(credentials, "_dpapi_unprotect", unprotect)
    return vault


def _archive(root: Path, *, n: int = 0, lineage: str = LINEAGE):
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "archive.db"
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute(
            "CREATE TABLE local_continuity_state "
            "(lineage_id TEXT NOT NULL, change_seq INTEGER NOT NULL)"
        )
        connection.execute(
            "INSERT INTO local_continuity_state VALUES (?, ?)",
            (lineage, n),
        )
        connection.commit()
    finally:
        connection.close()
    runtime = SimpleNamespace(db_path=db_path, credential_root=root / "cred")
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


def _set_lineage(db_path: Path, lineage: str) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute(
            "UPDATE local_continuity_state SET lineage_id=?", (lineage,)
        )
        connection.commit()
    finally:
        connection.close()


def _safe_relation(_context):
    return {"verdict": "safe_same_source", "reason": "wd4-status-fixture"}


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


class _Calls:
    def __init__(self):
        self.items: list[str] = []

    def add(self, name: str) -> None:
        self.items.append(name)


class _FakeBackup:
    def __init__(self, runtime, *, n: int, clock: dict, lineage: str = LINEAGE):
        self.runtime = runtime
        self.n = n
        self.clock = clock
        self.lineage = lineage
        self.calls = 0

    def create(
        self, target, *, password, cancel, progress=None, ai_portable=None
    ):
        self.calls += 1
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = f"WD4-SYNTHETIC-PACKAGE-{self.calls}-{self.n}".encode()
        path.write_bytes(data)
        snapshot_id = f"{self.calls:032x}"
        return SimpleNamespace(
            path=path,
            snapshot_id=snapshot_id,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            verified=True,
            manifest={"created_at": self.clock["now"].isoformat()},
            continuity=SimpleNamespace(
                lineage_id=self.lineage, change_seq=self.n
            ),
        )


class _FakeClient:
    def __init__(self, endpoint, calls: _Calls):
        self.endpoint = endpoint
        self.calls = calls
        self.versions = []
        self.uploads = []
        self.upload_error = None
        self.upload_gate: threading.Event | None = None
        self.upload_entered = threading.Event()
        self.gate_entered = threading.Event()

    def ensure_collection(self, *, timeout=None):
        self.calls.add("ensure_collection")
        return {"ok": True, "created": False}

    def list_versions(self):
        self.calls.add("list_versions")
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
        self.calls.add("upload")
        self.upload_entered.set()
        if self.upload_gate is not None:
            self.gate_entered.set()
            assert self.upload_gate.wait(10.0)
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
                wb.WebdavVersion(name=name, size=len(data), modified_at=None)
            )
        if progress is not None:
            progress(
                {"stage": "upload", "done": len(data), "total": len(data)}
            )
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


@contextmanager
def _status_host(
    root: Path,
    *,
    n: int = 0,
    now: datetime | None = None,
    seed: bool = True,
):
    now = now or datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    db_path, runtime = _archive(root, n=n)
    clock = {"now": now}
    calls = _Calls()
    backup = _FakeBackup(runtime, n=n, clock=clock)
    cred_root = root / "cred"
    store = wc.WebdavCredentialStore(cred_root)
    store.save(
        url="https://dav.example/backup/",
        username="teacher",
        password="secret",
    )
    endpoint = store.load()
    config_generation = endpoint.config_generation
    target = cs.target_key("webdav", endpoint.url, endpoint.username)
    client = _FakeClient(endpoint, calls)
    ledger = cs.ContinuityStore(cred_root, clock=lambda: clock["now"])
    ledger.sync_archive(LINEAGE, observed_n=n)
    if seed:
        ledger.record_target_consent(
            "webdav", target, config_generation, consent_version=1
        )
        ledger.record_base(
            "webdav",
            target,
            config_generation,
            snapshot_id="a" * 32,
            package_sha256="b" * 64,
            change_seq=n,
        )
        ledger.record_relation_result(
            "webdav",
            target,
            config_generation,
            {"classification": "covered", "reason": "COVERED"},
        )
    schedule_store = bc.ScheduleStore(cred_root)
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=None,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=root / "webdav-work",
        schedule_store=schedule_store,
        continuity_store=ledger,
        webdav_relation_decider=_safe_relation,
    )
    host.webdav_list_versions()
    ctx = SimpleNamespace(
        host=host,
        backup=backup,
        client=client,
        ledger=ledger,
        store=store,
        db_path=db_path,
        runtime=runtime,
        cred_root=cred_root,
        schedule_store=schedule_store,
        clock=clock,
        calls=calls,
        target=target,
        config_generation=config_generation,
    )
    try:
        yield ctx
    finally:
        host.retire()


def _base_ledger_status(**changes):
    status = {
        "available": True,
        "state": "covered",
        "local_change_seq": 0,
        "covered_change_seq": 0,
        "has_unuploaded_changes": False,
        "confirmed_upload_at": None,
        "adopted_at": None,
        "upload_unknown": False,
        "uploading": False,
        "restore_pending": False,
        "config_pending": False,
        "last_local_backup_at": None,
        "last_plan_success_at": None,
        "last_failure": None,
        "reasons": [],
    }
    status.update(changes)
    return status


def _base_snapshot(**changes):
    snapshot = {
        "device_id": "d" * 32,
        "generation": "g" * 32,
        "profile_id": LINEAGE,
        "restore_pending": False,
        "config_pending": False,
        "scope": {
            "target_consent": {
                "consented": True,
                "empty_root_confirmed": False,
            },
            "base": {"snapshot_id": "a" * 32, "change_seq": 0},
            "coverage": {
                "k": 0,
                "snapshot_id": "a" * 32,
                "package_sha256": "b" * 64,
            },
            "latest_confirmed_upload": None,
            "last_confirmed_upload": None,
            "last_adoption": None,
            "last_failure": None,
            "relation": {"classification": "covered", "reason": "COVERED"},
        },
        "operations": [],
        "last_local_success": None,
        "plan_success": None,
    }
    snapshot.update(changes)
    return snapshot


def _raw_view(
    *,
    available=True,
    configured=True,
    recovery_required=False,
    ledger_status=None,
    snapshot=None,
    check=None,
    active_operation_ids=None,
    unsaved_input=False,
    scope_identity="scope-" + "s" * 40,
    target="t" * 64,
    config_generation="c" * 32,
    archive_profile_id=LINEAGE,
    archive_change_seq=None,
    archive_last_change_at=None,
):
    return {
        "available": available,
        "configured": configured,
        "recovery_required": recovery_required,
        "scope_identity": scope_identity,
        "target": target,
        "config_generation": config_generation,
        "archive_profile_id": archive_profile_id,
        "archive_change_seq": archive_change_seq,
        "archive_last_change_at": archive_last_change_at,
        "ledger_status": ledger_status
        if ledger_status is not None
        else _base_ledger_status(),
        "snapshot": snapshot if snapshot is not None else _base_snapshot(),
        "check": check,
        "active_operation_ids": list(active_operation_ids or []),
        "unsaved_input": unsaved_input,
    }


def _parallel_texts(view) -> list[str]:
    return [item.get("text", "") for item in view.get("parallel", [])]


def test_status_priority_parallel_and_conservative_anomalies():
    import continuity_view as cv

    # Maintenance/review block is first; parallel risks are never hidden.
    view = cv.build_backup_workbench_status(
        _raw_view(
            recovery_required=True,
            unsaved_input=True,
            ledger_status=_base_ledger_status(
                state="unuploaded",
                local_change_seq=2,
                covered_change_seq=1,
                has_unuploaded_changes=True,
            ),
        )
    )
    assert view["main_status"] == "maintenance_blocked"
    assert view["main_text"] == "升级或恢复尚未核验，已暂停写入"
    assert view["has_unsaved_input"] is True
    assert view["has_unuploaded_changes"] is True
    assert "还有输入未保存" in _parallel_texts(view)
    assert "本机仍有修改未上传" in _parallel_texts(view)

    view = cv.build_backup_workbench_status(_raw_view(configured=False))
    assert view["main_status"] == "unconfigured"
    assert view["main_text"] == "尚未配置 WebDAV"

    no_base = _base_snapshot()
    no_base["scope"]["base"] = None
    no_base["scope"]["target_consent"] = None
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=no_base)
    )
    assert view["main_status"] == "no_trusted_base"
    assert view["main_text"] == "请选择接续来源"

    # Unresolved upload is distinct from a verified package waiting for its
    # descriptor and is shown before lower-priority relation/check states.
    snap = _base_snapshot()
    snap["operations"] = [
        {
            "operation_id": "op-unknown",
            "stage": "pending_result",
            "package_verified": False,
            "possibly_sent": True,
        }
    ]
    view = cv.build_backup_workbench_status(
        _raw_view(
            snapshot=snap,
            ledger_status=_base_ledger_status(
                state="unknown",
                local_change_seq=1,
                covered_change_seq=0,
                has_unuploaded_changes=True,
                upload_unknown=True,
                reasons=["UPLOAD_RESULT_UNKNOWN"],
            ),
        )
    )
    assert view["main_status"] == "upload_unknown"
    assert view["main_text"] == "上次上传结果待核对"
    assert view["upload_unknown"] is True
    assert view["package_verified_waiting_descriptor"] is False
    assert "本机仍有修改未上传" in _parallel_texts(view)

    snap = _base_snapshot()
    snap["scope"]["relation"] = {
        "classification": "diverged",
        "reason": "BOTH_MODIFIED",
        "branches": ["1" * 32, "2" * 32],
    }
    view = cv.build_backup_workbench_status(_raw_view(snapshot=snap))
    assert view["main_status"] == "diverged"
    assert view["main_text"] == "两边都有修改，请先保留两份"
    assert view["relation"] == {
        "classification": "diverged",
        "reason": "BOTH_MODIFIED",
        "branch_count": 2,
    }

    # External clue comes only from the actual WD3 reason/decision; a raw
    # listing count or an unrelated unknown reason cannot manufacture one.
    snap = _base_snapshot()
    snap["scope"]["relation"] = {
        "classification": "unknown",
        "reason": "PACKAGE_UNVERIFIED",
    }
    clue_check = {
        "state": "blocked",
        "classification": "needs_wd3",
        "reason": "PACKAGE_UNVERIFIED",
        "visible_count": 9,
        "decision": {
            "verdict": "unknown",
            "reason": "PACKAGE_UNVERIFIED",
            "relation": "unknown",
        },
    }
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=clue_check)
    )
    assert view["main_status"] == "external_clue"
    assert view["main_text"] == "可能有新版本，请核对"

    snap = _base_snapshot()
    snap["scope"]["relation"] = {
        "classification": "unknown",
        "reason": "BASE_UNVERIFIED",
    }
    check = {
        "state": "blocked",
        "classification": "needs_wd3",
        "reason": "BASE_UNVERIFIED",
        "visible_count": 9,
        "decision": {
            "verdict": "unknown",
            "reason": "BASE_UNVERIFIED",
            "relation": "unknown",
        },
    }
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=check)
    )
    assert view["main_status"] == "relation_unknown"
    assert view["main_text"] == "版本关系待核对"
    assert view["main_status"] != "external_clue"

    snap = _base_snapshot()
    snap["scope"]["relation"] = {
        "classification": "remote_successor",
        "reason": "UNIQUE_SUCCESSOR",
    }
    successor_check = {
        "state": "blocked",
        "classification": "needs_wd3",
        "reason": "UNIQUE_SUCCESSOR",
        "decision": {
            "verdict": "unknown",
            "reason": "UNIQUE_SUCCESSOR",
            "relation": "remote_successor",
        },
    }
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=successor_check)
    )
    assert view["main_status"] == "remote_successor"
    assert view["main_text"] == "另一台电脑有新版本"

    view = cv.build_backup_workbench_status(
        _raw_view(
            ledger_status=_base_ledger_status(
                state="unuploaded",
                local_change_seq=2,
                covered_change_seq=1,
                has_unuploaded_changes=True,
            )
        )
    )
    assert view["main_status"] == "local_unuploaded"
    assert view["main_text"] == "本机有修改未上传"

    check = {
        "state": "checking",
        "classification": "checking",
        "reason": None,
        "created_at": "2027-01-02T13:00:00Z",
        "updated_at": "2027-01-02T13:00:00Z",
        "completed_at": None,
        "decision": None,
    }
    view = cv.build_backup_workbench_status(_raw_view(check=check))
    assert view["main_status"] == "checking"
    assert view["main_text"] == "正在检查远端备份"

    offline = {
        "state": "error",
        "classification": "offline",
        "code": "WEBDAV_CONNECT_FAILED",
        "reason": "WEBDAV_CONNECT_FAILED",
        "completed_at": "2027-01-02T13:05:00Z",
        "decision": None,
    }
    view = cv.build_backup_workbench_status(_raw_view(check=offline))
    assert view["main_status"] == "offline"
    assert view["main_text"] == "当前离线，可继续在本机工作"
    assert view["offline"] is True
    # Table order keeps 本机未传 above offline; both remain visible together.
    view = cv.build_backup_workbench_status(
        _raw_view(
            check=offline,
            ledger_status=_base_ledger_status(
                state="unuploaded",
                local_change_seq=2,
                covered_change_seq=1,
                has_unuploaded_changes=True,
            ),
            unsaved_input=True,
        )
    )
    assert view["main_status"] == "local_unuploaded"
    assert view["main_text"] == "本机有修改未上传"
    assert view["offline"] is True
    assert "还有输入未保存" in _parallel_texts(view)
    assert "当前离线，远端情况未核实" in _parallel_texts(view)

    snap = _base_snapshot()
    snap["operations"] = [
        {
            "operation_id": "op-up",
            "stage": "uploading",
            "package_verified": False,
            "possibly_sent": True,
        }
    ]
    view = cv.build_backup_workbench_status(
        _raw_view(
            snapshot=snap,
            active_operation_ids=["op-up"],
            ledger_status=_base_ledger_status(
                state="unuploaded",
                local_change_seq=1,
                covered_change_seq=0,
                has_unuploaded_changes=True,
            ),
        )
    )
    assert view["main_status"] == "local_unuploaded"
    assert view["main_text"] == "本机有修改未上传"
    assert view["uploading"] is True
    assert view["upload_unknown"] is False
    assert "正在上传已保存的版本" in _parallel_texts(view)

    covered_check = {
        "state": "complete",
        "classification": "safe_same_source",
        "reason": "COVERED",
        "decision": {
            "verdict": "safe_same_source",
            "reason": "COVERED",
            "relation": "covered",
        },
    }
    covered_snap = _base_snapshot()
    covered_snap["scope"]["latest_confirmed_upload"] = {
        "at": "2027-01-02T09:00:00.000000Z",
        "n": 0,
        "snapshot_id": "a" * 32,
        "package_sha256": "b" * 64,
        "package_size": 10,
        "target_name": "kgm-backup-20270102T090000Z-" + "a" * 32 + ".kgmbackup",
        "trigger": "manual",
        "start_seq": 1,
    }
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=covered_snap, check=covered_check)
    )
    assert view["main_status"] == "covered"
    assert view["main_text"] == "本机已保存内容已备份到此目标"

    # Conservative anomaly copy; no raw untrusted code leaks through.
    bad = _base_ledger_status(
        state="unknown",
        reasons=[ERROR_SENTINEL],
        last_failure={"at": "not-a-time", "code": ERROR_SENTINEL},
    )
    snap = _base_snapshot()
    snap["scope"]["last_failure"] = {
        "at": "not-a-time",
        "code": ERROR_SENTINEL,
    }
    view = cv.build_backup_workbench_status(
        _raw_view(
            ledger_status=bad,
            snapshot=snap,
            scope_identity="scope-" + DEVICE_SENTINEL,
        )
    )
    rendered = json.dumps(view, ensure_ascii=False)
    assert ERROR_SENTINEL not in rendered
    assert DEVICE_SENTINEL not in rendered
    assert TARGET_NAME_SENTINEL not in rendered
    assert "待核对" in rendered or "未核对" in rendered
    assert view["last_failure"]["at"] is None
    # Same raw input is deterministic; a changed fact changes the revision.
    again = cv.build_backup_workbench_status(
        _raw_view(
            ledger_status=bad,
            snapshot=snap,
            scope_identity="scope-" + DEVICE_SENTINEL,
        )
    )
    assert view["view_revision"] == again["view_revision"]
    changed = cv.build_backup_workbench_status(
        _raw_view(
            ledger_status=bad,
            snapshot=snap,
            unsaved_input=True,
            scope_identity="scope-" + DEVICE_SENTINEL,
        )
    )
    assert changed["view_revision"] != view["view_revision"]
    assert view["scope_code"].startswith("scope_")
    assert DEVICE_SENTINEL not in view["scope_code"]
    # Legacy generation/plan/local times without current attribution are blank.
    snap = _base_snapshot()
    snap["last_local_success"] = {
        "at": "2027-01-02T11:00:00Z",
        "device_id": "d" * 32,
        "generation": "old-generation",
        "profile_id": LINEAGE,
    }
    snap["plan_success"] = {
        "at": "2027-01-02T10:00:00Z",
        "destination": "local",
        "device_id": "d" * 32,
        "generation": "g" * 32,
        "profile_id": LINEAGE,
        "target": "t" * 64,
        "config_generation": "c" * 32,
    }
    view = cv.build_backup_workbench_status(_raw_view(snapshot=snap))
    assert view["last_local_backup_at"] is None
    assert view["last_plan_success_at"] is None

    snap["last_local_success"]["generation"] = "g" * 32
    snap["plan_success"]["destination"] = "webdav"
    view = cv.build_backup_workbench_status(_raw_view(snapshot=snap))
    assert view["last_local_backup_at"] == "2027-01-02T11:00:00Z"
    assert view["last_plan_success_at"] == "2027-01-02T10:00:00Z"


def test_verified_package_waiting_descriptor_differs_from_unknown_upload(
    tmp_path, memory_dpapi
):
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path / "unresolved", n=1, now=now) as ctx:
        target_name = wb.remote_name_for(
            "c" * 32, now=now
        )
        ctx.ledger.begin_operation(
            "unresolved-op",
            kind="backup",
            category="webdav",
            target=ctx.target,
            config_generation=ctx.config_generation,
            trigger="manual",
        )
        ctx.ledger.freeze_operation(
            "unresolved-op",
            snapshot_id="c" * 32,
            n=1,
            package_sha256="4" * 64,
            package_size=10,
            target_name=target_name,
            manifest_created_at=now.isoformat(),
            lineage_id=LINEAGE,
        )
        ctx.ledger.mark_uploading(
            "unresolved-op",
            package_sha256="4" * 64,
            package_size=10,
            target_name=target_name,
        )
        ctx.ledger.record_upload_unproven(
            "unresolved-op",
            reason_code="BACKUP_UPLOAD_UNKNOWN",
            proof_kind="none",
            remote_name=target_name,
        )
        view = ctx.host.backup_workbench_status()
        assert view["upload_unknown"] is True
        assert view["uploading"] is False
        assert view["package_verified_waiting_descriptor"] is False
        assert view["main_status"] == "upload_unknown"
        assert view["main_text"] == "上次上传结果待核对"
        assert view["has_unuploaded_changes"] is True
        assert view["covered_change_seq"] is None

    with _status_host(tmp_path / "verified", n=1, now=now) as ctx:
        target_name = wb.remote_name_for("d" * 32, now=now)
        ctx.ledger.begin_operation(
            "verified-op",
            kind="backup",
            category="webdav",
            target=ctx.target,
            config_generation=ctx.config_generation,
            trigger="manual",
        )
        ctx.ledger.freeze_operation(
            "verified-op",
            snapshot_id="d" * 32,
            n=1,
            package_sha256="5" * 64,
            package_size=10,
            target_name=target_name,
            manifest_created_at=now.isoformat(),
            lineage_id=LINEAGE,
        )
        ctx.ledger.mark_uploading(
            "verified-op",
            package_sha256="5" * 64,
            package_size=10,
            target_name=target_name,
        )
        result = ctx.ledger.record_upload_proof(
            "verified-op",
            remote_name=target_name,
            remote_size=10,
            remote_sha256="5" * 64,
            descriptor_required=True,
        )
        assert result["state"] == "confirmed"
        view = ctx.host.backup_workbench_status()
        assert view["upload_unknown"] is False
        assert view["package_verified_waiting_descriptor"] is True
        assert view["descriptor_pending"] is True
        assert view["relation_pending"] is True
        assert view["main_status"] == "relation_unknown"
        assert view["main_text"] == "版本关系待核对"
        assert "备份已上传，接续信息待核对" in _parallel_texts(view)
        assert view["last_confirmed_upload_at"] == now.strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        assert view["covered_change_seq"] == 1
        assert view["has_unuploaded_changes"] is False
        assert ctx.host.continuity_status()["upload_unknown"] is False

        ctx.ledger.record_descriptor_failed(
            "verified-op", reason_code="WEBDAV_DESCRIPTOR_UPLOAD_FAILED"
        )
        after = ctx.host.backup_workbench_status()
        assert after["upload_unknown"] is False
        assert after["package_verified_waiting_descriptor"] is True
        assert after["main_status"] == "relation_unknown"
        assert after["last_confirmed_upload_at"] == view[
            "last_confirmed_upload_at"
        ]


def test_manual_09_and_scheduled_10_same_n_confirm_order_and_old_api(
    tmp_path, memory_dpapi
):
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="wd4-manual-09",
            password="pw",
            explicit_plaintext=False,
        )
        status = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert status["phase"] == "completed", status
        old_09 = ctx.host.continuity_status()
        assert old_09["confirmed_upload_at"] == "2027-01-02T09:00:00.000000Z"
        view_09 = ctx.host.backup_workbench_status()
        assert view_09["last_confirmed_upload_at"] == "2027-01-02T09:00:00.000000Z"
        assert view_09["last_confirmed_upload_trigger"] == "manual"
        assert view_09["covered_change_seq"] == 0
        assert view_09["last_plan_success_at"] is None

        ctx.clock["now"] = datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc)
        schedule = bc.BackupSchedule(
            enabled=True,
            destination="webdav",
            revision=17,
            encrypted=False,
            interval_hours=6,
        )
        ctx.schedule_store.save(schedule)
        # Saving a schedule changes its binding; establish the check for the
        # current schedule before asking the scheduled publish path to start.
        ctx.host.webdav_list_versions()
        scheduled = ctx.host._start_scheduled_backup(
            schedule, {"mode": "full"}
        )
        scheduled_status = _wait_phase(
            ctx.host, scheduled["request_id"], {"completed", "error"}
        )
        assert scheduled_status["phase"] == "completed", scheduled_status
        old_10 = ctx.host.continuity_status()
        # WD1 legacy field only moves with K; no new edit means K stays 0.
        assert old_10["confirmed_upload_at"] == old_09["confirmed_upload_at"]
        assert old_10["covered_change_seq"] == 0
        view_10 = ctx.host.backup_workbench_status()
        assert view_10["last_confirmed_upload_at"] == "2027-01-02T10:00:00.000000Z"
        assert view_10["last_confirmed_upload_trigger"] == "scheduled"
        assert view_10["covered_change_seq"] == 0
        assert view_10["local_change_seq"] == 0
        assert view_10["has_unuploaded_changes"] is False
        assert view_10["last_plan_success_at"] == "2027-01-02T10:00:00.000000Z"
        assert view_10["main_status"] == "covered"
        assert view_10["main_text"] == "本机已保存内容已备份到此目标"

        ctx.clock["now"] = datetime(2027, 1, 2, 11, 0, tzinfo=timezone.utc)
        local_name = "kgm-backup-20270102T110000Z-" + "e" * 32 + ".kgmbackup"
        local_target = ctx.host.register_target(
            tmp_path / "local" / local_name, local_name
        )
        ref_local = ctx.host.start_backup(
            request_id="wd4-local-11",
            target_id=local_target["target_id"],
            password="pw",
            explicit_plaintext=False,
        )
        local_status = _wait_phase(
            ctx.host, ref_local["request_id"], {"completed", "error"}
        )
        assert local_status["phase"] == "completed", local_status
        view_11 = ctx.host.backup_workbench_status()
        assert view_11["last_confirmed_upload_at"] == (
            "2027-01-02T10:00:00.000000Z"
        )
        assert view_11["last_confirmed_upload_trigger"] == "scheduled"
        assert view_11["last_local_backup_at"] == "2027-01-02T11:00:00.000000Z"
        assert view_11["last_plan_success_at"] == "2027-01-02T10:00:00.000000Z"
        assert ctx.host.continuity_status()["confirmed_upload_at"] == (
            "2027-01-02T09:00:00.000000Z"
        )


def test_clock_rollback_duplicate_and_late_old_operation_do_not_replace_latest(
    tmp_path, memory_dpapi
):
    start = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=1, now=start) as ctx:
        old_at = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        old_name = wb.remote_name_for("c" * 32, now=old_at)
        ctx.ledger.begin_operation(
            "late-old",
            kind="backup",
            category="webdav",
            target=ctx.target,
            config_generation=ctx.config_generation,
            trigger="manual",
        )
        ctx.ledger.freeze_operation(
            "late-old",
            snapshot_id="c" * 32,
            n=1,
            package_sha256="4" * 64,
            package_size=10,
            target_name=old_name,
            lineage_id=LINEAGE,
        )
        ctx.ledger.mark_uploading(
            "late-old",
            package_sha256="4" * 64,
            package_size=10,
            target_name=old_name,
        )

        at10 = datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc)
        ctx.clock["now"] = at10
        name10 = wb.remote_name_for("d" * 32, now=at10)
        ctx.ledger.begin_operation(
            "new-10",
            kind="backup",
            category="webdav",
            target=ctx.target,
            config_generation=ctx.config_generation,
            trigger="manual",
        )
        ctx.ledger.freeze_operation(
            "new-10",
            snapshot_id="d" * 32,
            n=1,
            package_sha256="5" * 64,
            package_size=10,
            target_name=name10,
            lineage_id=LINEAGE,
        )
        ctx.ledger.mark_uploading(
            "new-10",
            package_sha256="5" * 64,
            package_size=10,
            target_name=name10,
        )
        ctx.ledger.record_upload_proof(
            "new-10",
            remote_name=name10,
            remote_size=10,
            remote_sha256="5" * 64,
        )
        view10 = ctx.host.backup_workbench_status()
        assert view10["last_confirmed_upload_at"] == "2027-01-02T10:00:00.000000Z"

        at0930 = datetime(2027, 1, 2, 9, 30, tzinfo=timezone.utc)
        ctx.clock["now"] = at0930
        name0930 = wb.remote_name_for("e" * 32, now=at0930)
        ctx.ledger.begin_operation(
            "new-0930",
            kind="backup",
            category="webdav",
            target=ctx.target,
            config_generation=ctx.config_generation,
            trigger="scheduled",
            plan_revision=17,
        )
        ctx.ledger.freeze_operation(
            "new-0930",
            snapshot_id="e" * 32,
            n=1,
            package_sha256="6" * 64,
            package_size=10,
            target_name=name0930,
            lineage_id=LINEAGE,
        )
        ctx.ledger.mark_uploading(
            "new-0930",
            package_sha256="6" * 64,
            package_size=10,
            target_name=name0930,
        )
        ctx.ledger.record_upload_proof(
            "new-0930",
            remote_name=name0930,
            remote_size=10,
            remote_sha256="6" * 64,
        )
        view_rollback = ctx.host.backup_workbench_status()
        assert view_rollback["last_confirmed_upload_at"] == (
            "2027-01-02T09:30:00.000000Z"
        )
        assert view_rollback["last_confirmed_upload_trigger"] == "scheduled"

        # Duplicate proof of the same already-confirmed operation is inert.
        duplicate = ctx.ledger.record_upload_proof(
            "new-0930",
            remote_name=name0930,
            remote_size=10,
            remote_sha256="6" * 64,
        )
        assert duplicate["state"] == "confirmed"
        duplicate_view = ctx.host.backup_workbench_status()
        assert duplicate_view["last_confirmed_upload_at"] == (
            view_rollback["last_confirmed_upload_at"]
        )
        assert duplicate_view["view_revision"] == view_rollback["view_revision"]

        # A late answer for the older operation never replaces the newest
        # confirmation, even though it arrives later in wall-clock time.
        ctx.clock["now"] = datetime(2027, 1, 2, 11, 0, tzinfo=timezone.utc)
        late = ctx.ledger.record_upload_proof(
            "late-old",
            remote_name=old_name,
            remote_size=10,
            remote_sha256="4" * 64,
            reconcile=True,
        )
        assert late["state"] == "confirmed"
        late_view = ctx.host.backup_workbench_status()
        assert late_view["last_confirmed_upload_at"] == (
            "2027-01-02T09:30:00.000000Z"
        )
        assert late_view["last_confirmed_upload_trigger"] == "scheduled"
        assert ctx.host.continuity_status()["confirmed_upload_at"] == (
            "2027-01-02T10:00:00.000000Z"
        )


def test_restore_new_generation_old_time_is_not_reported_as_current(
    tmp_path, memory_dpapi
):
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="wd4-before-restore",
            password="pw",
            explicit_plaintext=False,
        )
        status = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert status["phase"] == "completed", status
        old_upload_at = ctx.host.continuity_status()["confirmed_upload_at"]
        old_view = ctx.host.backup_workbench_status()
        assert old_view["last_confirmed_upload_at"] == old_upload_at
        old_device = ctx.ledger.load()["device_id"]
        old_generation = ctx.ledger.load()["generation"]

        ctx.clock["now"] = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)
        transition_dict = {
            "operation_id": "r" * 32,
            "snapshot_id": "s" * 32,
            "package_sha256": "2" * 64,
            "package_bytes": 123,
            "source_revision": "rev",
            "target_revision": "rev",
            "source_continuity": {"lineage_id": LINEAGE, "change_seq": 0},
            "old_continuity": {"lineage_id": LINEAGE, "change_seq": 0},
            "target_continuity": {"lineage_id": LINEAGE, "change_seq": 0},
            "source_identity": {},
        }

        class Transition:
            def as_dict(self):
                return dict(transition_dict)

        origin_name = ctx.client.uploads[0]["name"]
        ctx.ledger.set_restore_context(
            "r" * 32,
            {
                "trusted": True,
                "kind": "webdav",
                "target": ctx.target,
                "config_generation": ctx.config_generation,
                "package_sha256": "2" * 64,
                "package_size": 123,
                "snapshot_id": "s" * 32,
                "target_name": origin_name,
            },
        )
        ctx.ledger.restore_pending(Transition())
        ctx.ledger.restore_installed(Transition())
        ctx.ledger.restore_reopened(Transition())
        ctx.ledger.restore_committed(Transition())
        new_state = ctx.ledger.load()
        assert new_state["device_id"] == old_device
        assert new_state["generation"] != old_generation

        # WD1's legacy field preserves its historical value, but the WD4
        # view leaves the new generation's current upload time empty.
        assert ctx.host.continuity_status()["confirmed_upload_at"] == old_upload_at
        new_view = ctx.host.backup_workbench_status()
        assert new_view["last_confirmed_upload_at"] is None
        assert new_view["last_confirmed_upload_trigger"] is None
        assert new_view["adopted_at"] == "2027-01-02T15:00:00.000000Z"
        assert new_view["scope_code"] != old_view["scope_code"]
        assert old_upload_at not in json.dumps(new_view, ensure_ascii=False)


def test_status_read_is_pure_no_network_no_write_and_serves_active_upload(
    tmp_path, memory_dpapi
):
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=now) as ctx:
        before_ledger = ctx.ledger.path.read_bytes()
        before_calls = list(ctx.calls.items)
        first = ctx.host.backup_workbench_status()
        second = ctx.host.backup_workbench_status()
        assert first == second
        assert ctx.ledger.path.read_bytes() == before_ledger
        assert ctx.calls.items == before_calls
        assert first["available"] is True
        assert first["retired"] is False if "retired" in first else True

        ctx.client.upload_gate = threading.Event()
        ctx.client.upload_entered.clear()
        ctx.client.gate_entered.clear()
        ref = ctx.host.start_webdav_backup(
            request_id="wd4-active-upload",
            password="pw",
            explicit_plaintext=False,
        )
        assert ctx.client.upload_entered.wait(10.0)
        assert ctx.client.gate_entered.wait(10.0)
        # A new saved edit while the upload is held must be listed alongside.
        _set_n(ctx.db_path, 1)
        ctx.backup.n = 1
        calls_before_view = list(ctx.calls.items)
        start = time.monotonic()
        held_view = ctx.host.backup_workbench_status()
        elapsed = time.monotonic() - start
        assert elapsed < 1.0
        assert held_view["uploading"] is True
        assert held_view["main_status"] == "local_unuploaded"
        assert held_view["main_text"] == "本机有修改未上传"
        assert "正在上传已保存的版本" in _parallel_texts(held_view)
        assert held_view["has_unuploaded_changes"] is True
        assert ctx.calls.items == calls_before_view
        assert ctx.ledger.path.read_bytes() != before_ledger  # mark_uploading wrote

        ctx.client.upload_gate.set()
        done = _wait_phase(
            ctx.host, ref["request_id"], {"completed", "error"}
        )
        assert done["phase"] == "completed", done
        final = ctx.host.backup_workbench_status()
        assert final["uploading"] is False
        assert final["covered_change_seq"] == 0
        assert final["local_change_seq"] == 1
        assert final["has_unuploaded_changes"] is True
        assert final["main_status"] == "local_unuploaded"
        assert final["last_confirmed_upload_at"] == (
            "2027-01-02T12:00:00.000000Z"
        )


def test_old_scope_archive_change_hides_unattributed_times(
    tmp_path, memory_dpapi
):
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="wd4-archive-before",
            password="pw",
            explicit_plaintext=False,
        )
        status = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert status["phase"] == "completed", status
        before = ctx.host.backup_workbench_status()
        assert before["last_confirmed_upload_at"] == (
            "2027-01-02T09:00:00.000000Z"
        )

        _set_lineage(ctx.db_path, "e" * 32)
        after = ctx.host.backup_workbench_status()
        assert after["last_confirmed_upload_at"] is None
        assert after["last_confirmed_upload_trigger"] is None
        assert after["has_unuploaded_changes"] is None
        assert after["main_status"] in {"no_trusted_base", "relation_unknown", "unknown"}
        assert after["scope_code"] != before["scope_code"]
        assert "2027-01-02T09:00:00.000000Z" not in json.dumps(
            after, ensure_ascii=False
        )


def test_a1_legacy_v2_restore_does_not_claim_previous_generation_upload(
    tmp_path, memory_dpapi
):
    """A1: old writer without latest_confirmed_upload must not steal 09:00."""

    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        # 09:00 manual success at N=0.
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="a1-manual-09",
            password="pw",
            explicit_plaintext=False,
        )
        status = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert status["phase"] == "completed", status
        old_09_at = ctx.host.continuity_status()["confirmed_upload_at"]
        assert old_09_at == "2027-01-02T09:00:00.000000Z"

        # 10:00 scheduled success at the same N=0.
        ctx.clock["now"] = datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc)
        schedule = bc.BackupSchedule(
            enabled=True,
            destination="webdav",
            revision=17,
            encrypted=False,
            interval_hours=6,
        )
        ctx.schedule_store.save(schedule)
        ctx.host.webdav_list_versions()
        scheduled = ctx.host._start_scheduled_backup(
            schedule, {"mode": "full"}
        )
        scheduled_status = _wait_phase(
            ctx.host, scheduled["request_id"], {"completed", "error"}
        )
        assert scheduled_status["phase"] == "completed", scheduled_status

        # 11:00 local full success.
        ctx.clock["now"] = datetime(2027, 1, 2, 11, 0, tzinfo=timezone.utc)
        local_name = "kgm-backup-20270102T110000Z-" + "e" * 32 + ".kgmbackup"
        local_target = ctx.host.register_target(
            tmp_path / "local" / local_name, local_name
        )
        ref_local = ctx.host.start_backup(
            request_id="a1-local-11",
            target_id=local_target["target_id"],
            password="pw",
            explicit_plaintext=False,
        )
        local_status = _wait_phase(
            ctx.host, ref_local["request_id"], {"completed", "error"}
        )
        assert local_status["phase"] == "completed", local_status

        # 12:00 failed upload, 13:00 check, 14:00 diverged relation.
        ctx.clock["now"] = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        name12 = wb.remote_name_for("6" * 32, now=ctx.clock["now"])
        ctx.ledger.begin_operation(
            "a1-fail-12",
            kind="backup",
            category="webdav",
            target=ctx.target,
            config_generation=ctx.config_generation,
            trigger="manual",
        )
        ctx.ledger.freeze_operation(
            "a1-fail-12",
            snapshot_id="6" * 32,
            n=0,
            package_sha256="7" * 64,
            package_size=10,
            target_name=name12,
            lineage_id=LINEAGE,
        )
        failed = ctx.ledger.record_operation_failure(
            "a1-fail-12", code="WEBDAV_UPLOAD_FAILED"
        )
        assert failed["state"] == "failed"
        ctx.clock["now"] = datetime(2027, 1, 2, 13, 0, tzinfo=timezone.utc)
        recheck_versions = ctx.host.webdav_list_versions()["versions"]
        assert len(recheck_versions) == 2
        ctx.clock["now"] = datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc)
        ctx.ledger.record_relation_result(
            "webdav",
            ctx.target,
            ctx.config_generation,
            {
                "classification": "diverged",
                "reason": "BOTH_MODIFIED",
                "branches": ["1" * 32, "2" * 32],
                "seen_branches": ["1" * 32, "2" * 32],
            },
        )

        # 15:00 trusted restore into a new generation.
        ctx.clock["now"] = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)
        old_device = ctx.ledger.load()["device_id"]
        old_generation = ctx.ledger.load()["generation"]
        transition_dict = {
            "operation_id": "r" * 32,
            "snapshot_id": "s" * 32,
            "package_sha256": "2" * 64,
            "package_bytes": 123,
            "source_revision": "rev",
            "target_revision": "rev",
            "source_continuity": {"lineage_id": LINEAGE, "change_seq": 0},
            "old_continuity": {"lineage_id": LINEAGE, "change_seq": 0},
            "target_continuity": {"lineage_id": LINEAGE, "change_seq": 0},
            "source_identity": {},
        }

        class Transition:
            def as_dict(self):
                return dict(transition_dict)

        origin_name = ctx.client.uploads[0]["name"]
        ctx.ledger.set_restore_context(
            "r" * 32,
            {
                "trusted": True,
                "kind": "webdav",
                "target": ctx.target,
                "config_generation": ctx.config_generation,
                "package_sha256": "2" * 64,
                "package_size": 123,
                "snapshot_id": "s" * 32,
                "target_name": origin_name,
            },
        )
        ctx.ledger.restore_pending(Transition())
        ctx.ledger.restore_installed(Transition())
        ctx.ledger.restore_reopened(Transition())
        ctx.ledger.restore_committed(Transition())
        restored = ctx.ledger.load()
        assert restored["device_id"] == old_device
        assert restored["generation"] != old_generation

        # Old writer v2: only last_confirmed_upload (copied for WD1) exists.
        raw_data = cs.ContinuityStore._parse_ledger_json(
            ctx.ledger.path.read_bytes()
        )
        for scope in raw_data.get("scopes", {}).values():
            scope.pop("latest_confirmed_upload", None)
        raw_data["checksum"] = cs._checksum(raw_data)
        ctx.ledger.path.write_bytes(cs._canonical(raw_data))

        new_scope = next(
            scope
            for scope in restored["scopes"].values()
            if scope.get("generation") == restored["generation"]
            and scope.get("target") == ctx.target
        )
        assert isinstance(new_scope.get("last_confirmed_upload"), dict)
        assert isinstance(new_scope.get("last_adoption"), dict)

        view = ctx.host.backup_workbench_status()
        assert view["last_confirmed_upload_at"] is None
        assert view["last_confirmed_upload_trigger"] is None
        assert view["last_local_backup_at"] is None
        assert view["adopted_at"] == "2027-01-02T15:00:00.000000Z"
        assert view["main_status"] != "covered"
        rendered = json.dumps(view, ensure_ascii=False)
        assert "2027-01-02T09:00:00.000000Z" not in rendered
        assert "2027-01-02T10:00:00.000000Z" not in rendered
        # WD1 compatibility field still preserves the historical value.
        assert ctx.host.continuity_status()["confirmed_upload_at"] == old_09_at
        # The old generation's own record remains attributable via its
        # confirmed operation; the restored generation stays blank.
        reread = ctx.ledger.load()
        old_scope = next(
            scope
            for scope in reread["scopes"].values()
            if scope.get("generation") == old_generation
            and scope.get("target") == ctx.target
        )
        migrated_new = next(
            scope
            for scope in reread["scopes"].values()
            if scope.get("generation") == reread["generation"]
            and scope.get("target") == ctx.target
        )
        assert old_scope.get("latest_confirmed_upload", {}).get("at") == (
            "2027-01-02T09:00:00.000000Z"
        )
        assert migrated_new.get("latest_confirmed_upload") is None


def test_a2_snapshot_detects_target_and_archive_changes_mid_read(
    tmp_path, memory_dpapi, monkeypatch
):
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path / "target-switch", n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="a2-seed-09",
            password="pw",
            explicit_plaintext=False,
        )
        done = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert done["phase"] == "completed", done
        before = ctx.host.backup_workbench_status()
        assert before["main_status"] == "covered"
        old_time = before["last_confirmed_upload_at"]
        assert old_time == "2027-01-02T09:00:00.000000Z"

        real_status = ctx.host._safe_continuity_status
        switched = {"done": False}

        def switch_after_status():
            result = real_status()
            if not switched["done"]:
                switched["done"] = True
                ctx.store.save(
                    url="https://new-target.example/backup/",
                    username="teacher",
                    password="secret",
                )
            return result

        monkeypatch.setattr(
            ctx.host, "_safe_continuity_status", switch_after_status
        )
        view = ctx.host.backup_workbench_status()
        assert switched["done"] is True
        assert view["main_status"] != "covered"
        assert view["last_confirmed_upload_at"] is None
        assert view["last_plan_success_at"] is None
        assert old_time not in json.dumps(view, ensure_ascii=False)
        # The retried view is the new target's coherent snapshot.
        next_view = ctx.host.backup_workbench_status()
        assert next_view["view_revision"] == view["view_revision"]
        assert next_view["last_confirmed_upload_at"] is None

    with _status_host(tmp_path / "archive-n", n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="a2-archive-09",
            password="pw",
            explicit_plaintext=False,
        )
        done = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert done["phase"] == "completed", done
        real_status = ctx.host._safe_continuity_status
        bumped = {"done": False}

        def bump_n_after_status():
            result = real_status()
            if not bumped["done"]:
                bumped["done"] = True
                _set_n(ctx.db_path, 1)
                ctx.backup.n = 1
            return result

        monkeypatch.setattr(
            ctx.host, "_safe_continuity_status", bump_n_after_status
        )
        view = ctx.host.backup_workbench_status()
        assert bumped["done"] is True
        assert view["main_status"] != "covered"
        assert view["has_unuploaded_changes"] is True
        assert view["local_change_seq"] == 1
        assert view["covered_change_seq"] == 0


def test_a2_read_only_status_missing_corrupt_legacy_and_resource_cache(
    tmp_path, memory_dpapi, monkeypatch
):
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        # Repeated status reads do not re-hash registered resources.
        resource_calls = []
        real_validate = ctx.host._validate_archive_resources

        def counted_validate(db_path):
            resource_calls.append(str(db_path))
            return real_validate(db_path)

        monkeypatch.setattr(
            ctx.host, "_validate_archive_resources", counted_validate
        )
        for _ in range(3):
            ctx.host.backup_workbench_status()
        assert len(resource_calls) == 1
        _set_n(ctx.db_path, 1)
        ctx.backup.n = 1
        ctx.host.backup_workbench_status()
        assert len(resource_calls) == 2
        _set_n(ctx.db_path, 0)
        ctx.backup.n = 0

        original = ctx.ledger.path.read_bytes()
        parked = ctx.ledger.path.with_name("continuity.a2-parked.json")
        ctx.ledger.path.rename(parked)
        try:
            missing = ctx.host.backup_workbench_status()
            assert missing["main_status"] != "covered"
            assert missing["last_confirmed_upload_at"] is None
            assert not ctx.ledger.path.exists()
            assert parked.read_bytes() == original
        finally:
            parked.rename(ctx.ledger.path)

        ctx.ledger.path.write_bytes(b"{broken-a2")
        corrupt = ctx.host.backup_workbench_status()
        assert corrupt["main_status"] == "ledger_corrupt"
        assert corrupt["last_confirmed_upload_at"] is None
        assert corrupt["has_unuploaded_changes"] is None
        ctx.ledger.path.write_bytes(original)

        # A valid v1 ledger read must not migrate, create backup or rewrite.
        data = cs.ContinuityStore._parse_ledger_json(original)
        data["version"] = cs.LEGACY_LEDGER_VERSION
        data["checksum"] = cs._checksum(data)
        v1_raw = cs._canonical(data)
        ctx.ledger.path.write_bytes(v1_raw)
        try:
            view = ctx.host.backup_workbench_status()
            assert view["available"] is True
            assert ctx.ledger.path.read_bytes() == v1_raw
            assert not ctx.ledger.backup_v1_path.exists()
        finally:
            ctx.ledger.path.write_bytes(original)


def test_a3_local_backup_time_survives_unconfigured_and_new_target(
    tmp_path, memory_dpapi
):
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc)
        ctx.ledger.record_plan_success(
            destination="webdav",
            name="kgm-backup-20270102T100000Z-" + "a" * 32 + ".kgmbackup",
            full=True,
            target=ctx.target,
            config_generation=ctx.config_generation,
        )
        ctx.clock["now"] = datetime(2027, 1, 2, 11, 0, tzinfo=timezone.utc)
        local_name = "kgm-backup-20270102T110000Z-" + "e" * 32 + ".kgmbackup"
        local_target = ctx.host.register_target(
            tmp_path / "local" / local_name, local_name
        )
        ref_local = ctx.host.start_backup(
            request_id="a3-local-11",
            target_id=local_target["target_id"],
            password="pw",
            explicit_plaintext=False,
        )
        local_status = _wait_phase(
            ctx.host, ref_local["request_id"], {"completed", "error"}
        )
        assert local_status["phase"] == "completed", local_status

        ctx.store.clear()
        unconfigured = ctx.host.backup_workbench_status()
        assert unconfigured["main_status"] == "unconfigured"
        assert unconfigured["last_local_backup_at"] == (
            "2027-01-02T11:00:00.000000Z"
        )
        assert unconfigured["last_plan_success_at"] is None
        assert unconfigured["last_confirmed_upload_at"] is None

        ctx.store.save(
            url="https://other-target.example/backup/",
            username="teacher",
            password="secret",
        )
        switched = ctx.host.backup_workbench_status()
        assert switched["main_status"] != "covered"
        assert switched["last_local_backup_at"] == (
            "2027-01-02T11:00:00.000000Z"
        )
        assert switched["last_plan_success_at"] is None
        assert switched["last_confirmed_upload_at"] is None


def test_a4_order_check_contract_and_green_light_evidence(tmp_path, memory_dpapi):
    import continuity_view as cv

    # Local unuploaded precedes uploading; both remain visible together.
    snap = _base_snapshot()
    snap["operations"] = [
        {
            "operation_id": "op-up",
            "stage": "uploading",
            "package_verified": False,
            "possibly_sent": True,
        }
    ]
    view = cv.build_backup_workbench_status(
        _raw_view(
            snapshot=snap,
            active_operation_ids=["op-up"],
            ledger_status=_base_ledger_status(
                state="unuploaded",
                local_change_seq=1,
                covered_change_seq=0,
                has_unuploaded_changes=True,
            ),
        )
    )
    assert view["main_status"] == "local_unuploaded"
    assert view["uploading"] is True
    assert "正在上传已保存的版本" in _parallel_texts(view)

    # Decision-only check contract (no duplicated top-level reason).
    snap = _base_snapshot()
    snap["scope"]["relation"] = None
    clue_check = {
        "state": "blocked",
        "classification": "needs_wd3",
        "reason": None,
        "decision": {
            "verdict": "unknown",
            "reason": "PACKAGE_UNVERIFIED",
            "relation": "unknown",
        },
    }
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=clue_check)
    )
    assert view["main_status"] == "external_clue"

    successor_check = {
        "state": "blocked",
        "classification": "needs_wd3",
        "reason": "UNIQUE_SUCCESSOR",
        "decision": {
            "verdict": "unknown",
            "reason": "UNIQUE_SUCCESSOR",
            "relation": "remote_successor",
        },
    }
    snap = _base_snapshot()
    snap["scope"]["relation"] = None
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=successor_check)
    )
    assert view["main_status"] == "remote_successor"

    # Historical/stale or invalidated successor is never trusted on cold open.
    snap = _base_snapshot()
    snap["scope"]["relation"] = {
        "classification": "remote_successor",
        "reason": "UNIQUE_SUCCESSOR",
    }
    view = cv.build_backup_workbench_status(_raw_view(snapshot=snap, check=None))
    assert view["main_status"] != "remote_successor"
    invalid_check = dict(successor_check)
    invalid_check["state"] = "invalidated"
    invalid_check["classification"] = "invalidated"
    view = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=invalid_check)
    )
    assert view["main_status"] != "remote_successor"

    # Editing after a historical successor cannot label it trusted.
    view = cv.build_backup_workbench_status(
        _raw_view(
            snapshot=snap,
            check=successor_check,
            ledger_status=_base_ledger_status(
                state="unuploaded",
                local_change_seq=2,
                covered_change_seq=1,
                has_unuploaded_changes=True,
            ),
        )
    )
    assert view["main_status"] != "remote_successor"
    assert view["main_status"] == "local_unuploaded"

    # Green requires same-generation success/adoption evidence.
    covered_check = {
        "state": "complete",
        "classification": "safe_same_source",
        "reason": "COVERED",
        "decision": {
            "verdict": "safe_same_source",
            "reason": "COVERED",
            "relation": "covered",
        },
    }
    snap = _base_snapshot()
    no_evidence = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=covered_check)
    )
    assert no_evidence["main_status"] != "covered"
    assert no_evidence["main_status"] == "relation_unknown"

    snap = _base_snapshot()
    snap["scope"]["latest_confirmed_upload"] = {
        "at": "2027-01-02T09:00:00.000000Z",
        "n": 0,
        "snapshot_id": "a" * 32,
        "package_sha256": "b" * 64,
        "package_size": 10,
        "target_name": "kgm-backup-20270102T090000Z-" + "a" * 32 + ".kgmbackup",
        "trigger": "manual",
        "start_seq": 1,
    }
    positive = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=covered_check)
    )
    assert positive["main_status"] == "covered"

    # Bad decision contract cannot green-light even with upload evidence.
    bad_decision = dict(covered_check)
    bad_decision["decision"] = {
        "verdict": "unknown",
        "reason": "PACKAGE_UNVERIFIED",
        "relation": "unknown",
    }
    bad = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=bad_decision)
    )
    assert bad["main_status"] != "covered"
    missing_decision = dict(covered_check)
    missing_decision.pop("decision")
    bad = cv.build_backup_workbench_status(
        _raw_view(snapshot=snap, check=missing_decision)
    )
    assert bad["main_status"] != "covered"

    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="a4-host-09",
            password="pw",
            explicit_plaintext=False,
        )
        done = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert done["phase"] == "completed", done
        check = ctx.host.webdav_check_status()
        assert isinstance(check.get("check_id"), str) and check["check_id"]
        view = ctx.host.backup_workbench_status()
        assert view["main_status"] == "covered"
        assert view["check_id"] == check["check_id"]
        with ctx.host._lock:
            ctx.host._cancel_webdav_checks_locked(
                "WEBDAV_CHECK_INVALIDATED", "synthetic invalidation"
            )
        invalidated = ctx.host.backup_workbench_status()
        assert invalidated["main_status"] != "covered"
        assert invalidated["check_id"] is None

        # Cold open with an old persisted successor relation and no current
        # check must not present it as a trusted new version.
        ctx.ledger.record_relation_result(
            "webdav",
            ctx.target,
            ctx.config_generation,
            {
                "classification": "remote_successor",
                "reason": "UNIQUE_SUCCESSOR",
                "branches": ["1" * 32],
                "seen_branches": ["1" * 32],
            },
        )
        cold = mh.MaintenanceHost(
            backup_service=ctx.backup,
            restore_core=None,
            webdav_store=ctx.store,
            webdav_client_factory=lambda _endpoint: ctx.client,
            webdav_work_root=tmp_path / "cold-work",
            schedule_store=ctx.schedule_store,
            continuity_store=ctx.ledger,
            webdav_relation_decider=_safe_relation,
        )
        try:
            cold_view = cold.backup_workbench_status()
            assert cold_view["main_status"] != "remote_successor"
            assert cold_view["main_status"] != "covered"
        finally:
            cold.retire()


def test_a5_observation_jpeg_tamper_move_and_mtime_preserved_replace(
    tmp_path, memory_dpapi
):
    """A5: direct WD1 validation and WD4 cache catch real asset identity changes."""
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        remote_name = wb.remote_name_for("a" * 32, now=ctx.clock["now"])
        ctx.ledger.begin_operation(
            "a5-upload",
            kind="backup",
            category="webdav",
            target=ctx.target,
            config_generation=ctx.config_generation,
            trigger="manual",
        )
        ctx.ledger.freeze_operation(
            "a5-upload",
            snapshot_id="a" * 32,
            n=0,
            package_sha256="b" * 64,
            package_size=10,
            target_name=remote_name,
            lineage_id=LINEAGE,
        )
        ctx.ledger.mark_uploading(
            "a5-upload",
            package_sha256="b" * 64,
            package_size=10,
            target_name=remote_name,
        )
        confirmed = ctx.ledger.record_upload_proof(
            "a5-upload",
            remote_name=remote_name,
            remote_size=10,
            remote_sha256="b" * 64,
        )
        assert confirmed["state"] == "confirmed"

        data_root = tmp_path / "data"
        ctx.runtime.data_dir = data_root
        photo = (
            data_root
            / "observations"
            / "assets"
            / "obs-game"
            / "asset-photo"
            / "original.jpg"
        )
        photo.parent.mkdir(parents=True)
        original = b"\xff\xd8\xff\xe0WD4-SYNTHETIC-GAME-JPEG-ORIGINAL\xff\xd9"
        tampered = bytearray(original)
        tampered[len(tampered) // 2] ^= 0x5A
        tampered = bytes(tampered)
        assert len(tampered) == len(original) and tampered != original
        photo.write_bytes(original)
        connection = sqlite3.connect(str(ctx.db_path))
        try:
            connection.execute(
                "CREATE TABLE local_observation_assets ("
                "relative_path TEXT, observation_id TEXT, id TEXT, "
                "content_hash TEXT, mime_type TEXT, width INTEGER, "
                "height INTEGER, orientation INTEGER, byte_size INTEGER)"
            )
            connection.execute(
                "INSERT INTO local_observation_assets VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    "observations/assets/obs-game/asset-photo/original.jpg",
                    "obs-game",
                    "asset-photo",
                    hashlib.sha256(original).hexdigest(),
                    "image/jpeg",
                    1,
                    1,
                    1,
                    len(original),
                ),
            )
            connection.commit()
        finally:
            connection.close()

        assert ctx.host._validate_archive_resources(ctx.db_path) is None
        first = ctx.host.backup_workbench_status()
        assert first["main_status"] == "covered"
        assert ctx.host.continuity_status()["state"] == "covered"

        # Same-size in-file mutation.
        with photo.open("r+b") as handle:
            handle.seek(len(original) // 2)
            handle.write(bytes([tampered[len(original) // 2]]))
        assert (
            ctx.host._validate_archive_resources(ctx.db_path)
            == "CONTINUITY_ARCHIVE_UNVERIFIED"
        )
        mutated = ctx.host.backup_workbench_status()
        assert mutated["main_status"] != "covered"
        assert ctx.host.continuity_status()["state"] != "covered"

        photo.write_bytes(original)
        assert ctx.host._validate_archive_resources(ctx.db_path) is None
        assert ctx.host.backup_workbench_status()["main_status"] == "covered"

        # Moved away.
        moved = photo.with_name("original.moved.jpg")
        photo.rename(moved)
        assert (
            ctx.host._validate_archive_resources(ctx.db_path)
            == "CONTINUITY_ARCHIVE_UNVERIFIED"
        )
        missing = ctx.host.backup_workbench_status()
        assert missing["main_status"] != "covered"
        assert ctx.host.continuity_status()["state"] != "covered"
        moved.rename(photo)
        assert ctx.host._validate_archive_resources(ctx.db_path) is None
        assert ctx.host.backup_workbench_status()["main_status"] == "covered"

        # Replace with same-size corrupt bytes while preserving mtime exactly.
        before_stat = photo.stat()
        replacement = photo.with_name("replacement.tmp")
        replacement.write_bytes(tampered)
        os.utime(
            replacement,
            ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns),
        )
        os.replace(replacement, photo)
        after_stat = photo.stat()
        assert after_stat.st_size == before_stat.st_size
        assert after_stat.st_mtime_ns == before_stat.st_mtime_ns
        assert (
            ctx.host._validate_archive_resources(ctx.db_path)
            == "CONTINUITY_ARCHIVE_UNVERIFIED"
        )
        replaced = ctx.host.backup_workbench_status()
        assert replaced["main_status"] != "covered"
        old_contract = ctx.host.continuity_status()
        assert old_contract["state"] != "covered"
        assert old_contract["upload_unknown"] is True


def test_a5_legacy_upload_migration_uses_scope_proof_not_timestamp_order(
    tmp_path, memory_dpapi
):
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        ctx.clock["now"] = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
        ref = ctx.host.start_webdav_backup(
            request_id="a5-clock-09",
            password="pw",
            explicit_plaintext=False,
        )
        done = _wait_phase(ctx.host, ref["request_id"], {"completed", "error"})
        assert done["phase"] == "completed", done
        raw_data = cs.ContinuityStore._parse_ledger_json(
            ctx.ledger.path.read_bytes()
        )
        scope = next(
            item
            for item in raw_data["scopes"].values()
            if item.get("target") == ctx.target
            and item.get("generation") == raw_data["generation"]
        )
        # Clock rollback can make an adoption time string later than the
        # confirmed upload; the current-scope operation proof still wins.
        scope["last_adoption"] = {
            "at": "2027-01-02T15:00:00.000000Z",
            "n": 0,
            "snapshot_id": "a" * 32,
            "package_sha256": "b" * 64,
            "package_size": 10,
        }
        scope.pop("latest_confirmed_upload", None)
        raw_data["checksum"] = cs._checksum(raw_data)
        ctx.ledger.path.write_bytes(cs._canonical(raw_data))
        reread = ctx.ledger.load()
        migrated = next(
            item
            for item in reread["scopes"].values()
            if item.get("generation") == reread["generation"]
            and item.get("target") == ctx.target
        )
        assert migrated["latest_confirmed_upload"]["at"] == (
            "2027-01-02T09:00:00.000000Z"
        )
        view = ctx.host.backup_workbench_status()
        assert view["last_confirmed_upload_at"] == (
            "2027-01-02T09:00:00.000000Z"
        )


def test_e_workbench_local_save_from_same_read_only_archive_row(tmp_path):
    import sqlite3

    import continuity_view as cv

    raw_time = "2027-01-02 10:00:00.123456"
    iso_time = "2027-01-02T10:00:00.123456Z"

    # Old simplified archive tables (no last_change_at column) stay usable.
    start = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    with _status_host(tmp_path, n=0, now=start) as ctx:
        legacy = ctx.host.backup_workbench_status()
        assert legacy["last_local_save_at"] is None
        # N=0 leaves the time blank even if a stray value were present.
        connection = sqlite3.connect(str(ctx.db_path))
        try:
            connection.execute(
                "ALTER TABLE local_continuity_state ADD COLUMN last_change_at TEXT"
            )
            connection.execute(
                "UPDATE local_continuity_state SET last_change_at = ?",
                (raw_time,),
            )
            connection.commit()
        finally:
            connection.close()
        assert ctx.host.backup_workbench_status()["last_local_save_at"] is None

        # N>0 with a strict WD1 naive-UTC timestamp is exposed as UTC ISO.
        connection = sqlite3.connect(str(ctx.db_path))
        try:
            connection.execute(
                "UPDATE local_continuity_state SET change_seq = 1, "
                "last_change_at = ?",
                (raw_time,),
            )
            connection.commit()
        finally:
            connection.close()
        view = ctx.host.backup_workbench_status()
        assert view["last_local_save_at"] == iso_time

        # Invalid calendar/time/format is blank, never substituted by other
        # timestamps (upload/check/adopt/local-folder etc.).
        for invalid in (
            "2027-02-30 10:00:00.000000",
            "2027-01-02 24:00:00.000000",
            "2027-01-02 10:00:00",
            "2027-01-02T10:00:00.000000Z",
            "not-a-time",
        ):
            connection = sqlite3.connect(str(ctx.db_path))
            try:
                connection.execute(
                    "UPDATE local_continuity_state SET last_change_at = ?",
                    (invalid,),
                )
                connection.commit()
            finally:
                connection.close()
            bad = ctx.host.backup_workbench_status()
            assert bad["last_local_save_at"] is None, invalid

        connection = sqlite3.connect(str(ctx.db_path))
        try:
            connection.execute(
                "UPDATE local_continuity_state SET last_change_at = ?",
                (raw_time,),
            )
            connection.commit()
        finally:
            connection.close()
        restored = ctx.host.backup_workbench_status()
        assert restored["last_local_save_at"] == iso_time

    # Projection independently requires available + valid lineage/N and never
    # depends on a configured target.
    def projection(**overrides):
        values = {
            "archive_change_seq": 1,
            "archive_last_change_at": raw_time,
        }
        values.update(overrides)
        return cv.build_backup_workbench_status(_raw_view(**values))

    independent = projection(configured=False)
    assert independent["last_local_save_at"] == iso_time
    assert independent["main_status"] == "unconfigured"
    for overrides in (
        {"available": False},
        {"archive_profile_id": None},
        {"archive_profile_id": "short"},
        {"archive_change_seq": 0},
        {"archive_change_seq": None},
        {"archive_last_change_at": None},
        {"archive_last_change_at": "2027-02-30 10:00:00.000000"},
        {"archive_last_change_at": "2027-01-02T10:00:00.000000Z"},
    ):
        assert projection(**overrides)["last_local_save_at"] is None, overrides
    # Other time fields never substitute for the active-archive save time.
    no_archive_time = cv.build_backup_workbench_status(
        _raw_view(
            archive_change_seq=1,
            archive_last_change_at=None,
        )
    )
    assert no_archive_time["last_local_save_at"] is None
    assert no_archive_time["last_local_backup_at"] is None
