"""Completion-proof, late-receipt and host download-block regressions.

All roots, identities, receipts and HKCU proof snapshots are synthetic.  The
registry reader is monkeypatched so no real teacher registry key is touched.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import d1_host_api
import update_install
import update_paths
from update_identity import AppIdentity
from update_process import ProcessIdentity

from test_update_failure_recovery import (
    CURRENT,
    FAILED_TARGET,
    NEWER_TARGET,
    _coordinator,
    _identity,
    _make_plan,
    _patch_plan,
    _pid,
    _write_record,
)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _filetime(dt: datetime) -> int:
    epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
    return int((dt.astimezone(timezone.utc) - epoch).total_seconds() * 10_000_000)


def _write_actual_identity(root: Path, version: str, identity=None) -> AppIdentity:
    actual = identity or _identity(version)
    app = root / "program" / "app"
    internal = app / "_internal"
    internal.mkdir(parents=True, exist_ok=True)
    (app / "KindergartenManager.exe").write_bytes(b"MZ synthetic")
    (internal / "build_identity.json").write_text(
        json.dumps(actual.as_dict(), ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return actual


def _completion_proof(
    identity: AppIdentity,
    root: Path,
    completed: datetime,
    **overrides: object,
) -> dict:
    proof = {
        "channel": identity.channel,
        "version": identity.version,
        "build_id": identity.build_id,
        "install_location": str(root / "program"),
        "display_version": identity.version,
        "comments": f"Windows 10 / 11 x64; build {identity.build_id}",
        "completed_filetime": _filetime(completed),
    }
    proof.update(overrides)
    return proof


def _set_running_process(
    monkeypatch,
    root: Path,
    *,
    creation_time: int | None = None,
    executable: str | Path | None = None,
) -> ProcessIdentity:
    exe = (
        Path(executable)
        if executable is not None
        else root / "program" / "app" / "KindergartenManager.exe"
    )
    created = (
        int(creation_time)
        if creation_time is not None
        else _filetime(datetime.now(timezone.utc))
    )
    running = ProcessIdentity(pid=4321, creation_time=created, executable=str(exe))
    monkeypatch.setattr(
        update_install, "current_process_identity", lambda: running
    )
    return running


def _success_record(plan, updated_at: str) -> None:
    receipt = {
        "schema_version": update_install.RECEIPT_SCHEMA,
        "plan_id": plan.plan_id,
        "nonce": plan.nonce,
        "version": plan.target["version"],
        "build_id": plan.target["build_id"],
        "app_id": plan.target["app_id"],
        "package_format": plan.target["package_format"],
        "database_revision": plan.target["database_revision"],
        "data_dir": plan.data_dir,
        "credential_root": plan.credential_root,
        "runtime_ready": True,
        "service_ready": True,
        "page_ready": True,
        "pid": 1234,
        "creation_time": 134000000000000000,
    }
    _write_record(
        plan,
        "success",
        None,
        updated_at=updated_at,
        receipt=receipt,
    )


def test_inno_completion_proof_releases_stale_unknown_without_editing_history(
    tmp_path, monkeypatch
):
    now = datetime.now(timezone.utc)
    unknown_time = now - timedelta(minutes=10)
    completed = now - timedelta(minutes=1)
    plan = _make_plan(tmp_path, plan_id=_pid("a"), target_version=FAILED_TARGET)
    _write_record(
        plan,
        "unknown",
        "INSTALL_READY_TIMEOUT",
        updated_at=_iso(unknown_time),
    )
    before = plan.result_path.read_bytes()
    identity = _write_actual_identity(tmp_path, NEWER_TARGET)
    proof = _completion_proof(identity, tmp_path, completed)
    monkeypatch.setattr(
        update_paths,
        "read_install_completion_proof",
        lambda channel: proof if channel == "preview" else None,
    )
    _set_running_process(monkeypatch, tmp_path)
    coordinator = _coordinator(tmp_path, NEWER_TARGET)
    # Explicitly prove the current page's business-ready ack first.
    coordinator.set_page_business_ready(True)
    state = coordinator.state()
    assert state["install_available"] is True
    assert state["install_state"] == "idle"
    assert state["install_reason"] is None
    assert state["unresolved_install"] is None
    assert plan.result_path.read_bytes() == before
    assert update_install.read_result(plan)["status"] == "unknown"


@pytest.mark.parametrize(
    "damage",
    [
        "none",
        "wrong-version",
        "wrong-build",
        "old-time",
        "future-time",
        "wrong-root",
        "wrong-channel",
        "display-mismatch",
        "comments-no-build",
        "version-only",
        "corrupt-time",
        "actual-identity-mismatch",
        "not-business-ready",
        "process-before-completion",
        "process-wrong-exe",
        "wrong-data-root",
        "wrong-credential-root",
    ],
)
def test_inno_completion_proof_rejections_keep_unknown_blocked(
    tmp_path, monkeypatch, damage
):
    root = tmp_path / damage
    now = datetime.now(timezone.utc)
    unknown_time = (now - timedelta(minutes=10)).replace(microsecond=0)
    completed = now - timedelta(minutes=1)
    plan = _make_plan(root, plan_id=_pid("a"), target_version=FAILED_TARGET)
    _write_record(
        plan,
        "unknown",
        "INSTALL_READY_TIMEOUT",
        updated_at=_iso(unknown_time),
    )
    actual_version = (
        FAILED_TARGET if damage == "actual-identity-mismatch" else NEWER_TARGET
    )
    identity = _write_actual_identity(root, actual_version)
    proof = _completion_proof(identity, root, completed)
    if damage == "none":
        proof = None
    elif damage == "wrong-version":
        proof["version"] = FAILED_TARGET
    elif damage == "wrong-build":
        proof["build_id"] = str(uuid.uuid4())
    elif damage == "old-time":
        proof["completed_filetime"] = _filetime(unknown_time)
    elif damage == "future-time":
        proof["completed_filetime"] = _filetime(now + timedelta(hours=1))
    elif damage == "wrong-root":
        proof["install_location"] = str(root / "other-program")
    elif damage == "wrong-channel":
        proof["channel"] = "stable"
    elif damage == "display-mismatch":
        proof["display_version"] = FAILED_TARGET
    elif damage == "comments-no-build":
        proof["comments"] = "Windows 10 / 11 x64; build missing"
    elif damage == "version-only":
        proof = {"version": NEWER_TARGET}
    elif damage == "corrupt-time":
        proof["completed_filetime"] = True
    monkeypatch.setattr(
        update_paths, "read_install_completion_proof", lambda channel: proof
    )
    if damage == "process-before-completion":
        _set_running_process(
            monkeypatch, root, creation_time=_filetime(completed) - 1
        )
    elif damage == "process-wrong-exe":
        _set_running_process(
            monkeypatch, root, executable=root / "other" / "KindergartenManager.exe"
        )
    else:
        _set_running_process(monkeypatch, root)
    if damage == "wrong-data-root":
        coordinator = update_install.InstallCoordinator(
            identity=_identity(NEWER_TARGET),
            data_dir=root / "other-data",
            credential_root=root / "credentials",
            install_root=root / "program",
            app_dir=root / "program" / "app",
            helper_command=["unused"],
            test_only=True,
        )
    elif damage == "wrong-credential-root":
        coordinator = update_install.InstallCoordinator(
            identity=_identity(NEWER_TARGET),
            data_dir=root / "data",
            credential_root=root / "other-credentials",
            install_root=root / "program",
            app_dir=root / "program" / "app",
            helper_command=["unused"],
            test_only=True,
        )
    else:
        coordinator = _coordinator(root, NEWER_TARGET)
    if damage != "not-business-ready":
        coordinator.set_page_business_ready(True)
    state = coordinator.state()
    assert state["install_available"] is False
    assert state["install_reason"] == "INSTALL_RESULT_UNKNOWN"


def test_inno_completion_proof_does_not_bypass_live_helper(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    plan = _make_plan(tmp_path, plan_id=_pid("a"), target_version=FAILED_TARGET)
    _write_record(
        plan,
        "unknown",
        "INSTALL_READY_TIMEOUT",
        updated_at=_iso(now - timedelta(minutes=10)),
    )
    identity = _write_actual_identity(tmp_path, NEWER_TARGET)
    proof = _completion_proof(identity, tmp_path, now - timedelta(minutes=1))
    update_install.write_helper_process(plan)
    monkeypatch.setattr(
        update_paths, "read_install_completion_proof", lambda channel: proof
    )
    _set_running_process(monkeypatch, tmp_path)
    coordinator = _coordinator(tmp_path, NEWER_TARGET)
    coordinator.set_page_business_ready(True)
    state = coordinator.state()
    assert state["install_available"] is False
    assert state["install_reason"] == "INSTALL_HELPER_ALIVE"
    assert state["unresolved_install"] is None


def test_inno_completion_history_requires_later_than_each_unknown(
    tmp_path, monkeypatch
):
    now = datetime.now(timezone.utc)
    first = _make_plan(tmp_path, plan_id=_pid("a"), target_version=FAILED_TARGET)
    second = _make_plan(tmp_path, plan_id=_pid("b"), target_version=FAILED_TARGET)
    _write_record(
        first,
        "unknown",
        "INSTALL_READY_TIMEOUT",
        updated_at=_iso(now - timedelta(minutes=20)),
    )
    _write_record(
        second,
        "unknown",
        "INSTALL_READY_TIMEOUT",
        updated_at=_iso(now - timedelta(minutes=5)),
    )
    identity = _write_actual_identity(tmp_path, NEWER_TARGET)
    proof = _completion_proof(identity, tmp_path, now - timedelta(minutes=10))
    monkeypatch.setattr(
        update_paths, "read_install_completion_proof", lambda channel: proof
    )
    _set_running_process(monkeypatch, tmp_path)
    coordinator = _coordinator(tmp_path, NEWER_TARGET)
    coordinator.set_page_business_ready(True)
    state = coordinator.state()
    assert state["install_available"] is False
    assert state["install_reason"] == "INSTALL_RESULT_UNKNOWN"
    proof = _completion_proof(identity, tmp_path, now - timedelta(minutes=1))
    monkeypatch.setattr(
        update_paths, "read_install_completion_proof", lambda channel: proof
    )
    assert _coordinator(tmp_path, NEWER_TARGET).state()["install_available"] is False
    coordinator.set_page_business_ready(True)
    assert coordinator.state()["install_available"] is True


def test_install_completion_record_parser_is_strict_and_bounded():
    dt = datetime.now(timezone.utc)
    filetime = _filetime(dt)
    low, high = filetime & 0xFFFFFFFF, (filetime >> 32) & 0xFFFFFFFF
    record = f"KGM1|1.0.4-test.20261219v1|build-1|preview|{low}:{high}"
    values = {
        "InstallLocation": r"C:\Programs\Preview",
        "DisplayVersion": "1.0.4-test.20261219v1",
        "Comments": "Windows 10 / 11 x64; build build-1",
        update_paths.INSTALL_COMPLETION_RECORD: record,
    }
    proof = update_paths.parse_install_completion_values(values, "preview")
    assert proof is not None
    assert proof["channel"] == "preview"
    assert proof["version"] == "1.0.4-test.20261219v1"
    assert proof["build_id"] == "build-1"
    assert proof["completed_filetime"] == filetime
    assert proof["install_location"] == r"C:\Programs\Preview"

    assert update_paths.parse_install_completion_values(values, "stable") is None
    wrong_channel = dict(values)
    wrong_channel[update_paths.INSTALL_COMPLETION_RECORD] = (
        f"KGM1|1.0.4-test.20261219v1|build-1|stable|{low}:{high}"
    )
    assert (
        update_paths.parse_install_completion_values(wrong_channel, "preview")
        is None
    )
    old_partial = {
        "InstallLocation": values["InstallLocation"],
        "DisplayVersion": values["DisplayVersion"],
        "Comments": values["Comments"],
    }
    assert update_paths.parse_install_completion_values(old_partial, "preview") is None
    huge = dict(values)
    huge[update_paths.INSTALL_COMPLETION_RECORD] = (
        "KGM1|1.0.4-test.20261219v1|build-1|preview|" + "9" * 5000 + ":1"
    )
    assert update_paths.parse_install_completion_values(huge, "preview") is None
    bad_types = dict(values)
    bad_types[update_paths.INSTALL_COMPLETION_RECORD] = 123
    assert update_paths.parse_install_completion_values(bad_types, "preview") is None


def _late_receipt_fixture(
    root: Path,
    monkeypatch,
    *,
    receipt_mutator=None,
    result_mutator=None,
    phases=None,
    raw_phase_file=None,
    current=None,
    identity_override=None,
):
    now = datetime.now(timezone.utc)
    unknown_time = now - timedelta(minutes=2)
    written_time = now - timedelta(minutes=1)
    plan = _make_plan(root, plan_id=_pid("b"), target_version=NEWER_TARGET)
    identity = _identity(NEWER_TARGET)
    actual = identity_override or identity
    target = dict(plan.target)
    target.update(
        {
            "app_id": identity.app_id,
            "channel": identity.channel,
            "version": identity.version,
            "build_id": identity.build_id,
            "package_format": identity.package_format,
            "database_revision": identity.database_revision,
        }
    )
    plan = _patch_plan(plan, target=target)
    _write_actual_identity(root, NEWER_TARGET, actual)
    details = {"pid": 4321}
    if result_mutator is not None:
        result_mutator(details)
    _write_record(
        plan,
        "unknown",
        "INSTALL_READY_TIMEOUT",
        updated_at=_iso(unknown_time),
        **details,
    )
    phase_dir = Path(plan.state_dir) / "phases"
    if raw_phase_file is not None:
        phase_dir.mkdir(parents=True, exist_ok=True)
        (phase_dir / "00000000000000000001.json").write_text(
            json.dumps(raw_phase_file), encoding="utf-8"
        )
    else:
        for item in phases or [
            {"phase": "new_app_moved"},
            {"phase": "new_process_started", "pid": 4321},
            {"phase": "unknown", "code": "INSTALL_READY_TIMEOUT"},
        ]:
            extra = {key: value for key, value in item.items() if key != "phase"}
            update_install._append_phase(plan, item["phase"], **extra)
    receipt = {
        "schema_version": update_install.RECEIPT_SCHEMA,
        "plan_id": plan.plan_id,
        "nonce": plan.nonce,
        "version": target["version"],
        "build_id": target["build_id"],
        "app_id": target["app_id"],
        "package_format": target["package_format"],
        "database_revision": target["database_revision"],
        "data_dir": plan.data_dir,
        "credential_root": plan.credential_root,
        "identity": identity.as_dict(),
        "pid": 4321,
        "creation_time": 134000000000000000,
        "executable": plan.new_app_path,
        "runtime_ready": True,
        "service_ready": True,
        "page_ready": True,
        "written_at": _iso(written_time),
    }
    if receipt_mutator is not None:
        receipt_mutator(receipt, plan, unknown_time, written_time)
    (Path(plan.state_dir) / "ready.json").write_text(
        json.dumps(receipt, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    running = current or ProcessIdentity(
        pid=4321,
        creation_time=134000000000000000,
        executable=plan.new_app_path,
    )
    monkeypatch.setattr(update_install, "current_process_identity", lambda: running)
    return plan


def test_late_timeout_receipt_for_same_running_process_releases_unknown(
    tmp_path, monkeypatch
):
    plan = _late_receipt_fixture(tmp_path, monkeypatch)
    before = plan.result_path.read_bytes()
    state = _coordinator(tmp_path, NEWER_TARGET).state()
    assert state["install_available"] is True
    assert state["install_state"] == "idle"
    assert state["install_reason"] is None
    assert plan.result_path.read_bytes() == before


@pytest.mark.parametrize(
    "damage",
    [
        "wrong-result-code",
        "result-pid-mismatch",
        "receipt-pid-mismatch",
        "creation-time-mismatch",
        "wrong-data-root",
        "wrong-credential-root",
        "wrong-executable",
        "ready-int-not-bool",
        "service-not-ready",
        "written-before-unknown",
        "wrong-nonce",
        "phase-pid-mismatch",
        "phase-failed",
        "phase-missing-started",
        "phase-non-string",
        "current-pid-mismatch",
        "current-executable-mismatch",
        "actual-identity-mismatch",
    ],
)
def test_late_timeout_receipt_rejections_stay_blocked(tmp_path, monkeypatch, damage):
    root = tmp_path / damage

    def result_mutator(details):
        if damage == "result-pid-mismatch":
            details["pid"] = 9999

    def receipt_mutator(receipt, plan, unknown_time, written_time):
        if damage == "receipt-pid-mismatch":
            receipt["pid"] = 9999
        elif damage == "creation-time-mismatch":
            receipt["creation_time"] = 134000000000000001
        elif damage == "wrong-data-root":
            receipt["data_dir"] = str(root / "other-data")
        elif damage == "wrong-credential-root":
            receipt["credential_root"] = str(root / "other-credentials")
        elif damage == "wrong-executable":
            receipt["executable"] = str(Path(plan.install_root) / "other.exe")
        elif damage == "ready-int-not-bool":
            receipt["runtime_ready"] = 1
        elif damage == "service-not-ready":
            receipt["service_ready"] = False
        elif damage == "written-before-unknown":
            receipt["written_at"] = _iso(unknown_time - timedelta(seconds=1))
        elif damage == "wrong-nonce":
            receipt["nonce"] = "wrong-nonce"

    phases = None
    raw_phase_file = None
    current = None
    identity_override = None
    if damage == "phase-pid-mismatch":
        phases = [
            {"phase": "new_app_moved"},
            {"phase": "new_process_started", "pid": 9999},
            {"phase": "unknown", "code": "INSTALL_READY_TIMEOUT"},
        ]
    elif damage == "phase-failed":
        phases = [
            {"phase": "new_app_moved"},
            {"phase": "new_process_started", "pid": 4321},
            {"phase": "failed"},
        ]
    elif damage == "phase-missing-started":
        phases = [
            {"phase": "new_app_moved"},
            {"phase": "unknown", "code": "INSTALL_READY_TIMEOUT"},
        ]
    elif damage == "phase-non-string":
        raw_phase_file = {"phase": 123}
    elif damage == "current-pid-mismatch":
        current = ProcessIdentity(
            pid=9999,
            creation_time=134000000000000000,
            executable=str(root / "program" / "app" / "KindergartenManager.exe"),
        )
    elif damage == "current-executable-mismatch":
        current = ProcessIdentity(
            pid=4321,
            creation_time=134000000000000000,
            executable=str(root / "other" / "KindergartenManager.exe"),
        )
    elif damage == "actual-identity-mismatch":
        identity_override = _identity(FAILED_TARGET)
    plan = _late_receipt_fixture(
        root,
        monkeypatch,
        receipt_mutator=receipt_mutator,
        result_mutator=result_mutator,
        phases=phases,
        raw_phase_file=raw_phase_file,
        current=current,
        identity_override=identity_override,
    )
    if damage == "wrong-result-code":
        raw = json.loads(plan.result_path.read_text(encoding="utf-8"))
        raw["code"] = "INSTALL_PROCESS_EXITED"
        plan.result_path.write_text(json.dumps(raw), encoding="utf-8")
    state = _coordinator(root, NEWER_TARGET).state()
    assert state["install_available"] is False
    if damage == "phase-non-string":
        assert state["install_reason"] == "INSTALL_PHASE_RECORD_INVALID"
    else:
        assert state["install_reason"] in (
            "INSTALL_RESULT_UNKNOWN",
            "INSTALL_RECOVERY_RECORD_INVALID",
            "INSTALL_RECOVERY_RECEIPT_INVALID",
        )


def test_late_timeout_receipt_rejects_current_data_root_mismatch(
    tmp_path, monkeypatch
):
    _late_receipt_fixture(tmp_path, monkeypatch)
    coordinator = update_install.InstallCoordinator(
        identity=_identity(NEWER_TARGET),
        data_dir=tmp_path / "other-data",
        credential_root=tmp_path / "credentials",
        install_root=tmp_path / "program",
        app_dir=tmp_path / "program" / "app",
        helper_command=["unused"],
        test_only=True,
    )
    state = coordinator.state()
    assert state["install_available"] is False
    assert state["install_reason"] == "INSTALL_RESULT_UNKNOWN"


def test_host_blocks_download_before_start_with_one_coordinator_snapshot():
    class FakeManager:
        identity = _identity(CURRENT)

        def __init__(self):
            self.download_calls = 0
            self.check_calls = 0

        def state(self):
            return {
                "state": "available",
                "download_available": True,
                "install_available": False,
                "target": {"version": NEWER_TARGET},
            }

        def check(self):
            self.check_calls += 1
            return {"state": "checking", "install_available": False}

        def download(self):
            self.download_calls += 1
            return {"state": "downloading", "install_available": False}

    class UnresolvedCoordinator:
        def __init__(self):
            self.state_calls = 0

        def state(self):
            self.state_calls += 1
            return {
                "install_state": "needs_review",
                "install_available": False,
                "install_reason": "INSTALL_RESULT_UNKNOWN",
                "install_result": {
                    "status": "unknown",
                    "code": "INSTALL_RESULT_UNKNOWN",
                },
            }

        def install_available(self):
            raise AssertionError("merge/guard must use the single state snapshot")

    manager = FakeManager()
    coordinator = UnresolvedCoordinator()
    host = d1_host_api.D1HostApi(
        launch_token="t",
        update_manager=manager,
        install_coordinator=coordinator,
    )
    assert (
        host.page_ready({"bridge_protocol": d1_host_api.BRIDGE_PROTOCOL})["accepted"]
        is True
    )
    snapshot = host.get_update_state()
    assert coordinator.state_calls == 1
    assert snapshot["download_available"] is False
    assert snapshot["install_state"] == "needs_review"
    checked = host.check_for_update()
    assert manager.check_calls == 1
    assert coordinator.state_calls == 2
    assert checked["state"] == "checking"
    blocked = host.start_update_download()
    assert manager.download_calls == 0
    assert coordinator.state_calls == 3
    assert blocked["state"] == "available"
    assert blocked["download_available"] is False


def test_host_normal_idle_coordinator_still_allows_download():
    class FakeManager:
        identity = _identity(CURRENT)

        def __init__(self):
            self.download_calls = 0

        def state(self):
            return {
                "state": "available",
                "download_available": True,
                "target": {"version": NEWER_TARGET},
            }

        def download(self):
            self.download_calls += 1
            return {
                "state": "downloading",
                "download_available": False,
                "install_available": False,
            }

    class IdleCoordinator:
        def __init__(self):
            self.state_calls = 0

        def state(self):
            self.state_calls += 1
            return {
                "install_state": "idle",
                "install_available": True,
                "install_reason": None,
                "install_result": None,
            }

    manager = FakeManager()
    coordinator = IdleCoordinator()
    host = d1_host_api.D1HostApi(
        launch_token="t",
        update_manager=manager,
        install_coordinator=coordinator,
    )
    assert (
        host.page_ready({"bridge_protocol": d1_host_api.BRIDGE_PROTOCOL})["accepted"]
        is True
    )
    result = host.start_update_download()
    assert manager.download_calls == 1
    assert result["state"] == "downloading"
    # One snapshot before download and one for the post-download merge.
    assert coordinator.state_calls == 2


P08_VERSION = "1.0.3-test.20261210v1"
P09_P10_VERSION = "1.0.3-test.20261210v2"
AFTER_FULL_INSTALL = "1.0.4-test.20261213v1"


def test_p08_p09_p10_history_reports_earliest_uncovered_p10_unknown(
    tmp_path,
):
    root = tmp_path / "p08-p09-p10"
    p08 = _make_plan(root, plan_id=_pid("1"), target_version=P08_VERSION)
    _success_record(p08, "2026-12-10T12:00:00Z")
    p09 = _make_plan(root, plan_id=_pid("2"), target_version=P09_P10_VERSION)
    _write_record(
        p09,
        "failed",
        "INSTALL_SWITCH_FAILED",
        updated_at="2026-12-10T12:30:00Z",
    )
    p10 = _make_plan(root, plan_id=_pid("3"), target_version=P09_P10_VERSION)
    _write_record(
        p10,
        "unknown",
        "INSTALL_PROCESS_EXITED",
        updated_at="2026-12-10T12:47:06Z",
        pid=4321,
        process_alive=False,
    )
    update_install._append_phase(p10, "new_app_moved")
    update_install._append_phase(p10, "new_process_started", pid=4321)
    update_install._append_phase(
        p10, "unknown", code="INSTALL_PROCESS_EXITED"
    )
    state = _coordinator(root, AFTER_FULL_INSTALL).state()
    assert state["install_available"] is False
    assert state["install_reason"] == "INSTALL_RESULT_UNKNOWN"
    assert state["unresolved_install"] == {
        "target_version": P09_P10_VERSION,
        "code": "INSTALL_PROCESS_EXITED",
        "updated_at": "2026-12-10T12:47:06Z",
    }
    assert state["last_install_failure"] is None
    rendered = json.dumps(state, ensure_ascii=False)
    assert p10.plan_id not in rendered
    assert p10.nonce not in rendered
    assert str(root) not in rendered


def test_unresolved_summary_picks_earliest_uncovered_and_clears_on_success(
    tmp_path, monkeypatch
):
    now = datetime.now(timezone.utc)
    root = tmp_path / "summary-order"
    early_covered = _make_plan(
        root, plan_id=_pid("1"), target_version=FAILED_TARGET
    )
    _write_record(
        early_covered,
        "unknown",
        "INSTALL_PROCESS_EXITED",
        updated_at=_iso(now - timedelta(minutes=40)),
    )
    success = _make_plan(root, plan_id=_pid("2"), target_version=FAILED_TARGET)
    _success_record(success, _iso(now - timedelta(minutes=35)))
    first_uncovered = _make_plan(
        root, plan_id=_pid("3"), target_version=NEWER_TARGET
    )
    _write_record(
        first_uncovered,
        "unknown",
        "INSTALL_READY_TIMEOUT",
        updated_at=_iso(now - timedelta(minutes=30)),
    )
    second_uncovered = _make_plan(
        root, plan_id=_pid("4"), target_version=NEWER_TARGET
    )
    _write_record(
        second_uncovered,
        "unknown",
        "INSTALL_PROCESS_EXITED",
        updated_at=_iso(now - timedelta(minutes=25)),
    )
    _set_running_process(monkeypatch, root)
    coordinator = _coordinator(root, NEWER_TARGET)
    state = coordinator.state()
    assert state["install_available"] is False
    assert state["unresolved_install"] == {
        "target_version": NEWER_TARGET,
        "code": "INSTALL_READY_TIMEOUT",
        "updated_at": _iso(now - timedelta(minutes=30)),
    }
    later = _make_plan(root, plan_id=_pid("5"), target_version=NEWER_TARGET)
    _success_record(later, _iso(now - timedelta(minutes=10)))
    state = coordinator.state()
    assert state["install_available"] is True
    assert state["install_reason"] is None
    assert state["unresolved_install"] is None


def test_host_page_business_ready_gates_completion_proof_for_current_ticket(
    tmp_path, monkeypatch
):
    now = datetime.now(timezone.utc)
    root = tmp_path / "host-ready-gate"
    unknown_time = now - timedelta(minutes=10)
    plan = _make_plan(root, plan_id=_pid("a"), target_version=FAILED_TARGET)
    _write_record(
        plan,
        "unknown",
        "INSTALL_PROCESS_EXITED",
        updated_at=_iso(unknown_time),
    )
    identity = _write_actual_identity(root, NEWER_TARGET)
    proof = _completion_proof(identity, root, now - timedelta(minutes=1))
    monkeypatch.setattr(
        update_paths,
        "read_install_completion_proof",
        lambda channel: proof if channel == "preview" else None,
    )
    _set_running_process(monkeypatch, root)
    coordinator = _coordinator(root, NEWER_TARGET)
    expected_summary = {
        "target_version": FAILED_TARGET,
        "code": "INSTALL_PROCESS_EXITED",
        "updated_at": _iso(unknown_time),
    }

    class FakeManager:
        identity = _identity(NEWER_TARGET)

        def state(self):
            return {
                "state": "idle",
                "reason": None,
                "target": None,
                "progress": {"downloaded": 0, "total": 0, "percent": 0},
                "download_available": False,
                "install_available": False,
            }

    host = d1_host_api.D1HostApi(
        launch_token="t",
        update_manager=FakeManager(),
        install_coordinator=coordinator,
    )
    bootstrap = host.get_bootstrap()
    ticket = bootstrap["page_ticket"]
    assert coordinator.state()["install_available"] is False
    assert coordinator.state()["unresolved_install"] == expected_summary

    # Business-ready before page_ready, with an old/missing ticket, or from a
    # retired host never marks the coordinator ready.
    assert host.page_business_ready({"page_ticket": ticket})["accepted"] is False
    assert coordinator.state()["unresolved_install"] == expected_summary
    assert host.page_ready(
        {"bridge_protocol": d1_host_api.BRIDGE_PROTOCOL, "page_ticket": ticket}
    )["accepted"] is True
    assert host.page_business_ready({"page_ticket": "old-ticket"})["accepted"] is False
    assert host.page_business_ready({})["accepted"] is False
    assert coordinator.state()["install_available"] is False
    snapshot = host.get_update_state()
    assert snapshot["unresolved_install"] == expected_summary

    assert host.page_business_ready({"page_ticket": ticket})["accepted"] is True
    released = coordinator.state()
    assert released["install_available"] is True
    assert released["install_reason"] is None
    assert released["unresolved_install"] is None
    assert host.get_update_state()["unresolved_install"] is None

    # A fresh bootstrap retires the old ticket and clears the confirmation.
    fresh = host.get_bootstrap()
    fresh_ticket = fresh["page_ticket"]
    assert coordinator.state()["install_available"] is False
    assert coordinator.state()["unresolved_install"] == expected_summary
    assert host.page_business_ready({"page_ticket": ticket})["accepted"] is False
    assert host.page_ready(
        {
            "bridge_protocol": d1_host_api.BRIDGE_PROTOCOL,
            "page_ticket": fresh_ticket,
        }
    )["accepted"] is True
    assert (
        host.page_business_ready({"page_ticket": fresh_ticket})["accepted"] is True
    )
    assert coordinator.state()["install_available"] is True

    host._retire()
    assert coordinator.state()["install_available"] is False
    assert coordinator.state()["unresolved_install"] == expected_summary
    assert (
        host.page_business_ready({"page_ticket": fresh_ticket})["accepted"] is False
    )


def test_unresolved_summary_falls_back_on_invalid_code_and_uses_utc(tmp_path):
    now = datetime.now(timezone.utc)
    # 08:47:06+08:00 is 00:47:06Z.
    plan = _make_plan(tmp_path, plan_id=_pid("a"), target_version=FAILED_TARGET)
    _write_record(
        plan,
        "unknown",
        "bad code with spaces/../private\nline",
        updated_at="2026-12-10T08:47:06+08:00",
    )
    state = _coordinator(tmp_path, FAILED_TARGET).state()
    assert state["install_reason"] == "INSTALL_RESULT_UNKNOWN"
    assert state["unresolved_install"] == {
        "target_version": FAILED_TARGET,
        "code": "INSTALL_RESULT_UNKNOWN",
        "updated_at": "2026-12-10T00:47:06Z",
    }
    rendered = json.dumps(state["unresolved_install"], ensure_ascii=False)
    assert "private" not in rendered
    assert str(tmp_path) not in rendered


def test_business_ready_publication_is_atomic_with_ticket_swap():
    class GateCoordinator:
        def __init__(self):
            self.ready = False
            self.entered = threading.Event()
            self.release = threading.Event()

        def set_page_business_ready(self, ready=True):
            if ready is True:
                self.entered.set()
                assert self.release.wait(5.0)
            self.ready = ready is True

    coordinator = GateCoordinator()
    host = d1_host_api.D1HostApi(
        launch_token="t",
        install_coordinator=coordinator,
    )
    ticket = host.get_bootstrap()["page_ticket"]
    assert host.page_ready(
        {"bridge_protocol": d1_host_api.BRIDGE_PROTOCOL, "page_ticket": ticket}
    )["accepted"] is True
    ready_results = []
    ready_thread = threading.Thread(
        target=lambda: ready_results.append(
            host.page_business_ready({"page_ticket": ticket})
        )
    )
    ready_thread.start()
    assert coordinator.entered.wait(5.0)
    bootstrap_results = []
    bootstrap_thread = threading.Thread(
        target=lambda: bootstrap_results.append(host.get_bootstrap())
    )
    bootstrap_thread.start()
    time.sleep(0.05)
    # The fresh bootstrap must wait for the in-flight ticket check/set to
    # finish; it cannot reset False in the middle and then be overwritten.
    assert bootstrap_thread.is_alive()
    assert bootstrap_results == []
    coordinator.release.set()
    ready_thread.join(timeout=5.0)
    bootstrap_thread.join(timeout=5.0)
    assert ready_results and ready_results[0]["accepted"] is True
    assert bootstrap_results and bootstrap_results[0]["page_ticket"] != ticket
    assert coordinator.ready is False
