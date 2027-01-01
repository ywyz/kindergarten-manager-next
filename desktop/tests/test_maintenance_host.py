"""B2 host maintenance coordinator: fake-core unit tests.

No real backup package, database, WebView2 window or network is used.  The
backup engine and restore core are explicit fakes; these tests pin the host
contract: request idempotency, foreign/conflicting refs, cancel/terminal
monotonicity, retirement, exact protection/reopen text and safe error DTOs.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import maintenance_host as mh


@dataclasses.dataclass(frozen=True)
class FakePreview:
    operation_id: str
    preview_id: str
    package_name: str = "sample.kgmbackup"
    package_bytes: int = 1234
    package_sha256: str = "0" * 64
    snapshot_id: str = "snap-1"
    created_at: str = "2026-10-31T00:00:00Z"
    app_version: str = "0.1.0"
    source_revision: str = "0005"
    target_revision: str = "0005"
    counts: dict = dataclasses.field(
        default_factory=lambda: {"daily_plans": 1, "observations": 2, "assets": 3}
    )
    profile_present: bool = True
    profile_name: str = "王老师"
    class_name: str = "中一班"
    term_names: tuple = ("上学期",)
    credential_configured: bool = False
    credential_ready: bool = True
    warnings: tuple = ()


@dataclasses.dataclass(frozen=True)
class FakePrepared:
    operation_id: str
    prepared_id: str = "prepared-1"
    package_sha256: str = "0" * 64
    db_sha256: str = "1" * 64
    assets_manifest_hash: str = "2" * 64
    resource_count: int = 0
    resource_bytes: int = 0
    auth_change_count: int = 0
    profile_present: bool = True


@dataclasses.dataclass(frozen=True)
class FakeInstall:
    operation_id: str
    state: str = "installed_retired"
    protection_display_path: str = ""
    receipt_id: str | None = "receipt-1"
    old_group_preserved: bool = True
    lease_released: bool = True
    reopen_required: bool = True
    warnings: tuple = ()


@dataclasses.dataclass(frozen=True)
class FakeCancel:
    operation_id: str
    state: str = "canceled"
    accepted: bool = True


@dataclasses.dataclass(frozen=True)
class FakeReopen:
    operation_id: str
    state: str = "reopened"
    prompt_sync_error: str | None = None
    notice: dict | None = None
    error_code: str | None = None


class FakeBackupCancelled(Exception):
    code = "LOCAL_BACKUP_CANCELLED"


class FakeBackup:
    def __init__(self):
        self.calls = 0
        self.gate = threading.Event()
        self.gate.set()

    def create(self, target, *, password, cancel, progress):
        self.calls += 1
        self.gate.wait(2.0)
        if cancel.is_set():
            raise FakeBackupCancelled("synthetic backup cancelled")
        return {"path": str(target), "password": password}


class FakeCore:
    def __init__(self):
        self.preview_calls = 0
        self.install_calls = 0
        self.reopen_calls = 0
        self.cancel_calls: list[str] = []
        self.events: list[str] = []
        self.reopen_state = "reopened"
        self.install_state = "installed_retired"
        self.reopen_required = True
        self.protection = r"C:\Users\synthetic\protection\kgm-restore-protection-1"
        self.preview_gate = threading.Event()
        self.preview_gate.set()
        self.install_gate = threading.Event()
        self.install_gate.set()
        self.switch_gate = threading.Event()
        self.switch_gate.set()
        self.preview_error: Exception | None = None
        self.prepare_error: Exception | None = None
        self.install_error: Exception | None = None
        self.reopen_error: Exception | None = None

    def preview(self, path, password, *, operation_id, cancel, progress):
        self.preview_calls += 1
        self.preview_gate.wait(2.0)
        if self.preview_error is not None:
            raise self.preview_error
        return FakePreview(operation_id=operation_id, preview_id="preview-1")

    def prepare(self, preview, *, cancel, progress):
        if self.prepare_error is not None:
            raise self.prepare_error
        return FakePrepared(operation_id=preview.operation_id)

    def install(self, prepared, *, hooks, cancel, progress):
        self.install_calls += 1
        self.install_gate.wait(2.0)
        if hooks is not None:
            if not hooks.wait_host_idle(cancel):
                raise mh.MaintenanceHostError("RESTORE_QUIESCE_FAILED", "idle")
            if not hooks.stop_transport():
                raise mh.MaintenanceHostError("RESTORE_QUIESCE_FAILED", "stop")
        if progress is not None:
            progress({"stage": "switch", "done": 0, "total": 1})
        self.switch_gate.wait(2.0)
        if self.install_error is not None:
            raise self.install_error
        return FakeInstall(
            operation_id=prepared.operation_id,
            state=self.install_state,
            protection_display_path=self.protection,
            reopen_required=self.reopen_required,
        )

    def cancel(self, operation_id):
        self.cancel_calls.append(operation_id)
        return FakeCancel(operation_id=operation_id)

    def reopen(self):
        self.reopen_calls += 1
        self.events.append("reopen")
        if self.reopen_error is not None:
            raise self.reopen_error
        return FakeReopen(operation_id="op", state=self.reopen_state)

    def recover(self):
        return {"state": "none"}


def wait_phase(host: mh.MaintenanceHost, request_id: str, phases, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            phase = result["status"]["phase"]
            if phase in phases:
                return result["status"]
        time.sleep(0.01)
    raise AssertionError(f"phase {phases} not reached: {host.query({'request_id': request_id})}")


def wait_absent(path: Path, timeout=3.0) -> None:
    """Wait for the worker's finally-block staging cleanup to finish."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not path.exists():
            return
        time.sleep(0.01)
    raise AssertionError(f"staging path still exists: {path}")


def wait_no_matches(root: Path, pattern: str, timeout=3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(root.glob(pattern)):
            return
        time.sleep(0.01)
    raise AssertionError(f"staging still exists: {pattern}")


@pytest.fixture()
def host(tmp_path: Path):
    backup = FakeBackup()
    core = FakeCore()
    host = mh.MaintenanceHost(backup_service=backup, restore_core=core)
    return host, backup, core


def _selection(host: mh.MaintenanceHost, name="sample.kgmbackup", encrypted=False):
    return host.register_selection(Path("C:/synthetic") / name, name, encrypted)


def test_backup_request_id_is_idempotent_and_conflicting_payload_refused(host):
    host, backup, _core = host
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    backup.gate.clear()
    first = host.start_backup(
        request_id="req-1",
        target_id=target["target_id"],
        password="pw",
        explicit_plaintext=False,
    )
    second = host.start_backup(
        request_id="req-1",
        target_id=target["target_id"],
        password="pw",
        explicit_plaintext=False,
    )
    assert first["operation_id"] == second["operation_id"]
    assert first["generation"] == second["generation"]
    assert backup.calls == 1
    with pytest.raises(mh.MaintenanceHostError) as conflict:
        host.start_backup(
            request_id="req-1",
            target_id=target["target_id"],
            password="different",
            explicit_plaintext=False,
        )
    assert conflict.value.code == "REQUEST_CONFLICT"
    backup.gate.set()
    wait_phase(host, "req-1", {"completed"})


def test_empty_password_never_downgrades_to_plaintext(host):
    host, _backup, _core = host
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    with pytest.raises(mh.MaintenanceHostError) as exc:
        host.start_backup(
            request_id="req-empty",
            target_id=target["target_id"],
            password="",
            explicit_plaintext=True,
        )
    assert exc.value.code == "PASSWORD_REQUIRED"
    with pytest.raises(mh.MaintenanceHostError) as exc:
        host.start_backup(
            request_id="req-plain",
            target_id=target["target_id"],
            password=None,
            explicit_plaintext=False,
        )
    assert exc.value.code == "PLAINTEXT_NOT_ACKNOWLEDGED"


def test_restore_preview_confirm_idempotent_and_foreign_refs_rejected(host):
    host, _backup, core = host
    selection = _selection(host)
    core.preview_gate.clear()
    ref = host.start_restore_verify(
        request_id="verify-1",
        selection_id=selection["selection_id"],
        password=None,
    )
    core.preview_gate.set()
    status = wait_phase(host, "verify-1", {"preview"})
    assert status["preview"]["preview_id"] == "preview-1"

    # A foreign request id pointing at this operation is not accepted.
    with pytest.raises(mh.MaintenanceHostError) as foreign:
        host.confirm_restore(
            request_id="foreign-request",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="not-the-token",
        )
    assert foreign.value.code == "PREVIEW_STALE"

    core.install_gate.clear()
    confirmed = host.confirm_restore(
        request_id="confirm-1",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    again = host.confirm_restore(
        request_id="confirm-1",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    assert confirmed["operation_id"] == again["operation_id"]
    with pytest.raises(mh.MaintenanceHostError) as conflict:
        host.confirm_restore(
            request_id="confirm-1",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="other-token",
        )
    assert conflict.value.code == "REQUEST_CONFLICT"
    core.install_gate.set()
    final = wait_phase(host, "confirm-1", {"completed", "error"})
    assert core.install_calls == 1
    assert final["phase"] == "completed"
    expected_notice = (
        "恢复前保护副本："
        r"C:\Users\synthetic\protection\kgm-restore-protection-1"
        "。自动保留，不会自动删除。"
    )
    assert final["protection"]["display_text"] == expected_notice
    assert host.completion_notice() == expected_notice


def test_duplicate_confirm_with_new_request_id_never_reinstalls(host):
    host, _backup, core = host
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-dup", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-dup", {"preview"})
    core.install_gate.clear()
    host.confirm_restore(
        request_id="confirm-first",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    # A second confirmation with a different request id while the first is
    # still in flight must not start a second install.
    with pytest.raises(mh.MaintenanceHostError) as stale:
        host.confirm_restore(
            request_id="confirm-second",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="preview-1",
        )
    assert stale.value.code == "PREVIEW_STALE"
    core.install_gate.set()
    wait_phase(host, "confirm-first", {"completed"})
    assert core.install_calls == 1
    # After completion, replaying the old preview with another request id is
    # still refused, and the completed result is unchanged.
    with pytest.raises(mh.MaintenanceHostError) as stale_after:
        host.confirm_restore(
            request_id="confirm-third",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="preview-1",
        )
    assert stale_after.value.code == "PREVIEW_STALE"
    assert core.install_calls == 1
    assert host.query({"request_id": "confirm-first"})["status"]["phase"] == "completed"


def test_recovery_required_blocks_new_operations_but_keeps_query(host):
    host, _backup, core = host
    core.install_state = "recovery_required"
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-rec", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-rec", {"preview"})
    host.confirm_restore(
        request_id="confirm-rec",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-rec", {"error"})
    assert status["error"]["code"] == "RESTORE_RECOVERY_REQUIRED"
    assert status["error"]["committed"] is True
    assert status["phase"] == "error"
    # The old operation can still be queried; no new operation may start
    # until the app restarts and resolves the journal.
    assert host.query({"request_id": "confirm-rec"})["state"] == "found"
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    with pytest.raises(mh.MaintenanceHostError) as blocked_backup:
        host.start_backup(
            request_id="req-after-rec",
            target_id=target["target_id"],
            password=None,
            explicit_plaintext=True,
        )
    assert blocked_backup.value.code == "RECOVERY_REQUIRED"
    with pytest.raises(mh.MaintenanceHostError) as blocked_verify:
        host.start_restore_verify(
            request_id="verify-after-rec",
            selection_id=selection["selection_id"],
            password=None,
        )
    assert blocked_verify.value.code == "RECOVERY_REQUIRED"


def test_rejected_start_is_queryable_by_same_request_id(host):
    host, _backup, _core = host
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    with pytest.raises(mh.MaintenanceHostError) as rejected:
        host.start_backup(
            request_id="rejected-backup",
            target_id=target["target_id"],
            password="",
            explicit_plaintext=True,
        )
    assert rejected.value.code == "PASSWORD_REQUIRED"
    result = host.query({"request_id": "rejected-backup"})
    assert result["state"] == "found"
    status = result["status"]
    assert status["phase"] == "error"
    assert status["error"]["code"] == "PASSWORD_REQUIRED"
    # A lost reply can be retried with the same request id: it resolves to
    # the same terminal record instead of starting a second side effect.
    ref = host.start_backup(
        request_id="rejected-backup",
        target_id=target["target_id"],
        password="",
        explicit_plaintext=True,
    )
    assert ref["operation_id"] == status["operation_id"]
    assert host.query({"request_id": "rejected-backup"})["status"]["error"]["code"] == "PASSWORD_REQUIRED"


def test_rejected_confirm_is_queryable_and_preview_stays_usable(host):
    host, _backup, core = host
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-stale", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-stale", {"preview"})
    with pytest.raises(mh.MaintenanceHostError) as rejected:
        host.confirm_restore(
            request_id="rejected-confirm",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="wrong-token",
        )
    assert rejected.value.code == "PREVIEW_STALE"
    result = host.query({"request_id": "rejected-confirm"})
    assert result["state"] == "found"
    assert result["status"]["error"]["code"] == "PREVIEW_STALE"
    # The rejection record did not overwrite the real preview.
    assert host.query({"request_id": "verify-stale"})["status"]["phase"] == "preview"
    host.confirm_restore(
        request_id="good-confirm",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    final = wait_phase(host, "good-confirm", {"completed", "error"})
    assert final["phase"] == "completed"
    assert core.install_calls == 1


def test_old_host_retires_before_core_reopen(host):
    host, _backup, core = host
    host.before_reopen = lambda: core.events.append("retire-old")
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-order", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-order", {"preview"})
    host.confirm_restore(
        request_id="confirm-order",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-order", {"completed", "error"})
    assert status["phase"] == "completed"
    assert core.events == ["retire-old", "reopen"]


def test_before_reopen_failure_never_opens_new_engine(host):
    host, _backup, core = host
    def fail_retire():
        raise RuntimeError("synthetic retire failure")
    host.before_reopen = fail_retire
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-retire-fail",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-retire-fail", {"preview"})
    host.confirm_restore(
        request_id="confirm-retire-fail",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-retire-fail", {"error"})
    assert status["error"]["code"] == "RESTORE_RESTART_REQUIRED"
    assert status["error"]["committed"] is True
    assert core.reopen_calls == 0
    with pytest.raises(mh.MaintenanceHostError) as blocked:
        host.start_restore_verify(
            request_id="verify-after-retire-fail",
            selection_id=selection["selection_id"],
            password=None,
        )
    assert blocked.value.code == "RECOVERY_REQUIRED"


def test_canceled_after_transport_stop_reports_restart_not_cancelled():
    backup = FakeBackup()
    core = FakeCore()
    core.install_state = "canceled"

    class Hooks:
        def wait_host_idle(self, cancel):
            return True
        def stop_transport(self):
            return True

    host = mh.MaintenanceHost(
        backup_service=backup, restore_core=core, hooks=Hooks()
    )
    selection = host.register_selection(Path("C:/synthetic/x.kgmbackup"), "x", False)
    ref = host.start_restore_verify(
        request_id="verify-cancel-transport",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-cancel-transport", {"preview"})
    host.confirm_restore(
        request_id="confirm-cancel-transport",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-cancel-transport", {"error", "cancelled"})
    assert status["phase"] == "error"
    assert status["error"]["code"] == "RESTORE_RESTART_REQUIRED"
    assert status["error"]["committed"] is True


def test_failed_keep_old_after_transport_stop_reports_restart_not_unchanged():
    backup = FakeBackup()
    core = FakeCore()
    core.install_state = "failed_keep_old"
    core.reopen_required = False

    class Hooks:
        def wait_host_idle(self, cancel):
            return True
        def stop_transport(self):
            return True

    host = mh.MaintenanceHost(
        backup_service=backup, restore_core=core, hooks=Hooks()
    )
    selection = host.register_selection(Path("C:/synthetic/x.kgmbackup"), "x", False)
    ref = host.start_restore_verify(
        request_id="verify-failed-transport",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-failed-transport", {"preview"})
    host.confirm_restore(
        request_id="confirm-failed-transport",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-failed-transport", {"error"})
    assert status["error"]["code"] == "RESTORE_RESTART_REQUIRED"
    assert status["error"]["committed"] is True
    assert "未更改" not in status["error"]["message"]


def test_protection_verify_progress_stays_cancellable():
    backup = FakeBackup()

    class ProtectionCore(FakeCore):
        def __init__(self):
            super().__init__()
            self.at_verify = threading.Event()
            self.release = threading.Event()

        def install(self, prepared, *, hooks, cancel, progress):
            progress(
                {
                    "stage": "verify",
                    "done": 0,
                    "total": 1,
                    "message_key": "verify protection snapshot",
                }
            )
            self.at_verify.set()
            assert self.release.wait(3)
            return FakeInstall(
                operation_id=prepared.operation_id,
                state="canceled" if cancel.is_set() else "installed_retired",
                protection_display_path="synthetic protection",
                reopen_required=False,
            )

    core = ProtectionCore()
    host = mh.MaintenanceHost(backup_service=backup, restore_core=core)
    selection = host.register_selection(Path("C:/synthetic/x.kgmbackup"), "x", False)
    ref = host.start_restore_verify(
        request_id="verify-protection",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-protection", {"preview"})
    host.confirm_restore(
        request_id="confirm-protection",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    assert core.at_verify.wait(3)
    before = host.query({"request_id": "confirm-protection"})["status"]
    assert before["phase"] == "protection"
    assert before["progress"]["stage"] == "校验数据"
    ack = host.cancel(
        {"operation_id": ref["operation_id"], "generation": ref["generation"]}
    )
    assert ack["accepted"] is True
    assert ack["state"] != "too_late"
    core.release.set()
    final = wait_phase(host, "confirm-protection", {"cancelled", "error", "completed"})
    assert final["phase"] == "cancelled"
    assert core.reopen_calls == 0


def test_progress_keys_are_mapped_to_teacher_text():
    class ProgressBackup:
        def __init__(self):
            self.gate = threading.Event()

        def create(self, target, *, password, cancel, progress):
            progress(
                {
                    "stage": "prepare",
                    "done": 1,
                    "total": 2,
                    "message_key": "copy_database",
                }
            )
            self.gate.wait(2)
            return {"output": str(target)}

    backup = ProgressBackup()
    host = mh.MaintenanceHost(backup_service=backup)
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    host.start_backup(
        request_id="req-progress",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    deadline = time.monotonic() + 2
    progress = None
    while time.monotonic() < deadline:
        status = host.query({"request_id": "req-progress"})["status"]
        progress = status.get("progress")
        if progress:
            break
        time.sleep(0.01)
    assert progress is not None
    assert progress["stage"] == "准备恢复文件"
    assert progress["message"] == "复制数据库"
    assert "prepare" not in str(progress)
    assert "copy_database" not in str(progress)
    backup.gate.set()
    wait_phase(host, "req-progress", {"completed"})


def test_unknown_progress_keys_get_neutral_chinese():
    class ProgressBackup:
        def __init__(self):
            self.gate = threading.Event()

        def create(self, target, *, password, cancel, progress):
            progress(
                {
                    "stage": "future_stage",
                    "done": 0,
                    "total": 0,
                    "message_key": "future_key",
                }
            )
            self.gate.wait(2)
            return {"output": str(target)}

    backup = ProgressBackup()
    host = mh.MaintenanceHost(backup_service=backup)
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    host.start_backup(
        request_id="req-future-progress",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    deadline = time.monotonic() + 2
    progress = None
    while time.monotonic() < deadline:
        progress = host.query({"request_id": "req-future-progress"})["status"].get("progress")
        if progress:
            break
        time.sleep(0.01)
    assert progress is not None
    assert progress["stage"] == "维护操作进行中"
    assert progress["message"] == "正在处理"
    backup.gate.set()
    wait_phase(host, "req-future-progress", {"completed"})


def test_wrong_password_retry_then_cancel_has_no_abandoned_active(host):
    host, _backup, core = host
    core.preview_error = mh.MaintenanceHostError("WRONG_PASSWORD", "bad")
    selection = _selection(host, encrypted=True)
    old = host.start_restore_verify(
        request_id="wrong-password",
        selection_id=selection["selection_id"],
        password="wrong",
    )
    wait_phase(host, "wrong-password", {"password"})
    core.preview_error = None
    new = host.start_restore_verify(
        request_id="correct-password",
        selection_id=selection["selection_id"],
        password="correct",
    )
    wait_phase(host, "correct-password", {"preview"})
    ack = host.cancel(
        {"operation_id": new["operation_id"], "generation": new["generation"]}
    )
    assert ack == {"accepted": True, "state": "cancelled"}
    assert host.has_active_operation() is False
    # The superseded wrong-password request remains readable by requestId,
    # but its core verification was retired, not left active.
    old_status = host.query({"request_id": "wrong-password"})["status"]
    assert old_status["phase"] == "password"
    assert old_status["error"]["code"] == "WRONG_PASSWORD"
    assert old["operation_id"] in core.cancel_calls
    assert new["operation_id"] in core.cancel_calls


def test_wrong_password_stays_on_password_phase(host):
    host, _backup, core = host
    core.preview_error = mh.MaintenanceHostError("WRONG_PASSWORD", "bad")
    selection = _selection(host, encrypted=True)
    host.start_restore_verify(
        request_id="verify-bad",
        selection_id=selection["selection_id"],
        password="wrong",
    )
    status = wait_phase(host, "verify-bad", {"password", "error"})
    assert status["phase"] == "password"
    assert status["error"]["code"] == "WRONG_PASSWORD"
    assert "SQL" not in status["error"]["message"]


def test_reopen_failure_is_committed_and_uses_exact_text(host):
    host, _backup, core = host
    core.reopen_state = "reopen_failed"
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-2", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-2", {"preview"})
    host.confirm_restore(
        request_id="confirm-2",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-2", {"error"})
    assert status["error"]["code"] == "REOPEN_FAILED"
    assert status["error"]["message"] == "资料已恢复，重新打开失败，请重启应用"
    assert status["error"]["committed"] is True
    assert status["protection"]["display_text"].startswith("恢复前保护副本：")
    assert status["reopened"] is False


def test_prepare_failure_before_live_change_keeps_unchanged_claim(host):
    host, _backup, core = host
    core.prepare_error = RuntimeError("synthetic prepare failure")
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-8", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-8", {"preview"})
    host.confirm_restore(
        request_id="confirm-8",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-8", {"error"})
    assert status["error"]["committed"] is False
    assert "当前档案未更改" in status["error"]["message"]
    assert core.install_calls == 0


def test_unexpected_install_exception_blocks_new_operations_as_recovery(host):
    host, _backup, core = host
    core.install_error = RuntimeError("synthetic post-rename failure")
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-9", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-9", {"preview"})
    host.confirm_restore(
        request_id="confirm-9",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-9", {"error"})
    assert status["error"]["committed"] is True
    assert "请重启应用核对当前档案" in status["error"]["message"]
    with pytest.raises(mh.MaintenanceHostError) as blocked:
        host.start_restore_verify(
            request_id="verify-after-install-error",
            selection_id=selection["selection_id"],
            password=None,
        )
    assert blocked.value.code == "RECOVERY_REQUIRED"


def test_failed_keep_old_without_live_change_allows_a_new_attempt(host):
    host, _backup, core = host
    core.install_state = "failed_keep_old"
    core.reopen_required = False
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-10", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-10", {"preview"})
    host.confirm_restore(
        request_id="confirm-10",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-10", {"error"})
    assert status["error"]["committed"] is False
    # No live change was reported: a new preview may start without a restart.
    again = host.start_restore_verify(
        request_id="verify-10-retry",
        selection_id=selection["selection_id"],
        password=None,
    )
    assert again["operation_id"] != ref["operation_id"]


def test_unexpected_reopen_exception_after_install_uses_reopen_failed(host):
    host, _backup, core = host
    core.reopen_error = RuntimeError("synthetic engine failure")
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-7", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-7", {"preview"})
    host.confirm_restore(
        request_id="confirm-7",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-7", {"error"})
    assert status["error"]["code"] == "REOPEN_FAILED"
    assert status["error"]["message"] == "资料已恢复，重新打开失败，请重启应用"
    assert status["error"]["committed"] is True


def test_reopen_host_failure_is_reopen_failed_not_completed(tmp_path):
    _backup = FakeBackup()
    core = FakeCore()
    calls = []

    def reopen_host():
        calls.append("reopen-host")
        return {"state": "reopen_failed", "code": "REOPEN_PAGE_TIMEOUT"}

    host = mh.MaintenanceHost(
        backup_service=_backup, restore_core=core, reopen_host=reopen_host
    )
    selection = host.register_selection(Path("C:/synthetic/x.kgmbackup"), "x", False)
    ref = host.start_restore_verify(
        request_id="verify-3", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-3", {"preview"})
    host.confirm_restore(
        request_id="confirm-3",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-3", {"error"})
    assert calls == ["reopen-host"]
    assert status["error"]["code"] == "REOPEN_FAILED"
    assert status["error"]["committed"] is True
    with pytest.raises(mh.MaintenanceHostError) as blocked:
        host.start_restore_verify(
            request_id="verify-after-reopen-failed",
            selection_id=selection["selection_id"],
            password=None,
        )
    assert blocked.value.code == "RECOVERY_REQUIRED"


def test_failed_keep_old_is_honest_about_restart_requirement(host):
    host, _backup, core = host
    core.install_state = "failed_keep_old"
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-5", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-5", {"preview"})
    host.confirm_restore(
        request_id="confirm-5",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-5", {"error"})
    assert status["error"]["code"] == "RESTORE_RESTART_REQUIRED"
    assert status["error"]["committed"] is True
    assert "未更改" not in status["error"]["message"]
    with pytest.raises(mh.MaintenanceHostError) as blocked:
        host.start_restore_verify(
            request_id="verify-after-restart-required",
            selection_id=selection["selection_id"],
            password=None,
        )
    assert blocked.value.code == "RECOVERY_REQUIRED"


def test_failed_keep_old_before_live_change_keeps_unchanged_claim(host):
    host, _backup, core = host
    core.install_state = "failed_keep_old"
    core.reopen_required = False
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-6", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-6", {"preview"})
    host.confirm_restore(
        request_id="confirm-6",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-6", {"error"})
    assert status["error"]["code"] == "RESTORE_FAILED"
    assert status["error"]["committed"] is False
    assert "当前档案未更改" in status["error"]["message"]


def test_cancel_after_transport_stop_is_too_late_not_fake_cancelled():
    backup = FakeBackup()
    core = FakeCore()

    class Hooks:
        def __init__(self):
            self.stopped = 0

        def wait_host_idle(self, cancel):
            return True

        def stop_transport(self):
            self.stopped += 1
            return True

    hooks = Hooks()
    host = mh.MaintenanceHost(
        backup_service=backup, restore_core=core, hooks=hooks
    )
    selection = host.register_selection(Path("C:/synthetic/x.kgmbackup"), "x", False)
    ref = host.start_restore_verify(
        request_id="verify-switch", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-switch", {"preview"})
    core.switch_gate.clear()
    host.confirm_restore(
        request_id="confirm-switch",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    status = wait_phase(host, "confirm-switch", {"switching"})
    assert status["phase"] == "switching"
    ack = host.cancel(
        {"operation_id": ref["operation_id"], "generation": ref["generation"]}
    )
    assert ack == {"accepted": False, "state": "too_late"}
    core.switch_gate.set()
    final = wait_phase(host, "confirm-switch", {"completed", "error"})
    assert final["phase"] == "completed"
    assert hooks.stopped == 1


def test_cancel_is_terminal_and_late_ack_does_not_regress(host):
    host, backup, _core = host
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    backup.gate.clear()
    ref = host.start_backup(
        request_id="req-cancel",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    ack = host.cancel({"operation_id": ref["operation_id"], "generation": ref["generation"]})
    assert ack == {"accepted": True, "state": "unknown"}
    backup.gate.set()
    wait_phase(host, "req-cancel", {"cancelled"})
    late = host.cancel({"operation_id": ref["operation_id"], "generation": ref["generation"]})
    assert late["accepted"] is False
    assert late["state"] == "completed"


def test_retired_host_refuses_old_confirm_without_install(host):
    host, _backup, core = host
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-retired-confirm",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-retired-confirm", {"preview"})
    host.retire()
    with pytest.raises(mh.MaintenanceHostError) as retired:
        host.confirm_restore(
            request_id="confirm-after-retire",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="preview-1",
        )
    assert retired.value.code == "HOST_RETIRED"
    assert core.install_calls == 0
    # The old preview is still queryable read-only for the closing page.
    assert host.query({"request_id": "verify-retired-confirm"})["status"]["phase"] == "preview"


def test_retire_keeps_old_status_query_but_refuses_new_start(host):
    host, backup, _core = host
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    backup.gate.clear()
    host.start_backup(
        request_id="req-retire",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    host.retire()
    # The old window may still poll its own operation.
    assert host.query({"request_id": "req-retire"})["state"] == "found"
    with pytest.raises(mh.MaintenanceHostError) as retired:
        host.start_backup(
            request_id="req-new",
            target_id=target["target_id"],
            password=None,
            explicit_plaintext=True,
        )
    assert retired.value.code == "HOST_RETIRED"
    backup.gate.set()
    # Retirement does not cancel an already accepted old operation: it keeps
    # running to a terminal state while the old window may poll it read-only.
    wait_phase(host, "req-retire", {"completed"})


def test_cancel_preview_retires_the_confirmation_token(host):
    host, _backup, _core = host
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-preview-cancel",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-preview-cancel", {"preview"})
    ack = host.cancel(
        {"operation_id": ref["operation_id"], "generation": ref["generation"]}
    )
    assert ack == {"accepted": True, "state": "cancelled"}
    assert _core.cancel_calls == [ref["operation_id"]]
    assert host.query({"request_id": "verify-preview-cancel"})["status"]["phase"] == "cancelled"
    with pytest.raises(mh.MaintenanceHostError) as stale:
        host.confirm_restore(
            request_id="confirm-after-preview-cancel",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="preview-1",
        )
    assert stale.value.code == "PREVIEW_STALE"


def test_active_operation_probe_tracks_terminal_state(host):
    host, backup, _core = host
    target = host.register_target(Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup")
    assert host.has_active_operation() is False
    backup.gate.clear()
    host.start_backup(
        request_id="req-active",
        target_id=target["target_id"],
        password=None,
        explicit_plaintext=True,
    )
    assert host.has_active_operation() is True
    backup.gate.set()
    wait_phase(host, "req-active", {"completed"})
    assert host.has_active_operation() is False


def test_unknown_query_and_foreign_generation_do_not_match(host):
    host, _backup, _core = host
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-4", selection_id=selection["selection_id"], password=None
    )
    wait_phase(host, "verify-4", {"preview"})
    assert host.query({"operation_id": ref["operation_id"], "generation": 999}) == {
        "state": "unknown"
    }
    assert host.query({"operation_id": "not-an-op", "generation": ref["generation"]}) == {
        "state": "unknown"
    }


class FakeWeeklyManager:
    """Trusted A-wiring fake; never evidence that D's manager is integrated."""

    def __init__(self, *, block_resume_suffix: str | None = None):
        self.owners: set[str] = set()
        self.pause_calls: list[str] = []
        self.resume_calls: list[str] = []
        self.wait_calls: list[float] = []
        self.block_resume_suffix = block_resume_suffix
        self.resume_entered = threading.Event()
        self.resume_release = threading.Event()
        self.resume_release.set()
        self._lock = threading.Lock()

    def pause(self, *, owner: str) -> None:
        self.pause_calls.append(owner)
        with self._lock:
            self.owners.add(owner)

    def resume(self, *, owner: str) -> None:
        self.resume_calls.append(owner)
        if self.block_resume_suffix and owner.endswith(self.block_resume_suffix):
            self.resume_entered.set()
            assert self.resume_release.wait(3.0)
        with self._lock:
            self.owners.discard(owner)

    def wait_idle(self, *, timeout: float = 60.0, cancel=None) -> bool:
        self.wait_calls.append(timeout)
        return True

    def owner_snapshot(self) -> set[str]:
        with self._lock:
            return set(self.owners)


def wait_owners(manager: FakeWeeklyManager, expected: set[str], timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if manager.owner_snapshot() == expected:
            return
        time.sleep(0.01)
    raise AssertionError(
        f"owners {manager.owner_snapshot()} != {expected}"
    )


class BrokenThread:
    def __init__(self, *args, **kwargs):
        pass

    def start(self) -> None:
        raise RuntimeError("synthetic thread start failure")


def test_backup_thread_start_failure_releases_owner_and_terminalizes(monkeypatch):
    manager = FakeWeeklyManager()
    host = mh.MaintenanceHost(
        backup_service=FakeBackup(), weekly_export_manager=manager
    )
    target = host.register_target(
        Path("C:/synthetic/backup.kgmbackup"), "backup.kgmbackup"
    )
    monkeypatch.setattr(mh.threading, "Thread", BrokenThread)
    with pytest.raises(mh.MaintenanceHostError) as exc:
        host.start_backup(
            request_id="start-fail-backup",
            target_id=target["target_id"],
            password=None,
            explicit_plaintext=True,
        )
    assert exc.value.code == "HOST_WORKER_START_FAILED"
    assert manager.owner_snapshot() == set()
    assert host.has_active_operation() is False
    status = host.query({"request_id": "start-fail-backup"})["status"]
    assert status["phase"] == "error"
    assert status["error"]["code"] == "HOST_WORKER_START_FAILED"


def test_preview_thread_start_failure_releases_owner_and_terminalizes(monkeypatch):
    manager = FakeWeeklyManager()
    host = mh.MaintenanceHost(
        backup_service=FakeBackup(),
        restore_core=FakeCore(),
        weekly_export_manager=manager,
    )
    selection = _selection(host)
    monkeypatch.setattr(mh.threading, "Thread", BrokenThread)
    with pytest.raises(mh.MaintenanceHostError) as exc:
        host.start_restore_verify(
            request_id="start-fail-verify",
            selection_id=selection["selection_id"],
            password=None,
        )
    assert exc.value.code == "HOST_WORKER_START_FAILED"
    assert manager.owner_snapshot() == set()
    assert host.has_active_operation() is False
    status = host.query({"request_id": "start-fail-verify"})["status"]
    assert status["phase"] == "error"
    assert status["error"]["code"] == "HOST_WORKER_START_FAILED"


def test_install_thread_start_failure_releases_owner_and_terminalizes(monkeypatch):
    manager = FakeWeeklyManager()
    host = mh.MaintenanceHost(
        backup_service=FakeBackup(),
        restore_core=FakeCore(),
        weekly_export_manager=manager,
    )
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-before-install-start-fail",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-before-install-start-fail", {"preview"})
    wait_owners(manager, set())
    monkeypatch.setattr(mh.threading, "Thread", BrokenThread)
    with pytest.raises(mh.MaintenanceHostError) as exc:
        host.confirm_restore(
            request_id="start-fail-install",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token="preview-1",
        )
    assert exc.value.code == "HOST_WORKER_START_FAILED"
    assert manager.owner_snapshot() == set()
    assert host.has_active_operation() is False
    status = host.query({"request_id": "start-fail-install"})["status"]
    assert status["phase"] == "error"
    assert status["error"]["code"] == "HOST_WORKER_START_FAILED"


def test_preview_finally_cannot_release_new_install_owner():
    manager = FakeWeeklyManager(block_resume_suffix=":verify")
    manager.resume_release.clear()
    core = FakeCore()
    host = mh.MaintenanceHost(
        backup_service=FakeBackup(),
        restore_core=core,
        weekly_export_manager=manager,
    )
    selection = _selection(host)
    ref = host.start_restore_verify(
        request_id="verify-owner-race",
        selection_id=selection["selection_id"],
        password=None,
    )
    wait_phase(host, "verify-owner-race", {"preview"})
    assert manager.resume_entered.wait(3.0)
    verify_owner = f"host:{ref['operation_id']}:verify"
    install_owner = f"host:{ref['operation_id']}:install"
    assert manager.owner_snapshot() == {verify_owner}

    core.install_gate.clear()
    host.confirm_restore(
        request_id="confirm-owner-race",
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token="preview-1",
    )
    assert install_owner in manager.owner_snapshot()

    # The old preview worker now leaves its finally.  It may release only its
    # own verify owner; the install stage must stay paused.
    manager.resume_release.set()
    wait_owners(manager, {install_owner})
    core.install_gate.set()
    wait_phase(host, "confirm-owner-race", {"completed", "error"})
    wait_owners(manager, set())


# ---------------------------------------------------------------------------
# WebDAV host operations (fake store/client; real private staging primitive)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class FakeUpload:
    name: str
    size: int
    already_published: bool = False
    verified: bool = True
    proof_kind: str = "sha256"
    remote_sha256: str | None = None
    remote_size: int | None = None
    proof_name: str | None = None


@dataclasses.dataclass(frozen=True)
class FakeDownload:
    name: str
    size: int
    sha256: str = "0" * 64
    encrypted: bool = True


class FakeWebdavEndpoint:
    def __init__(self, url="https://dav.example/backup/", username="teacher"):
        self.url = url
        self.username = username
        self.password = "secret"


class FakeWebdavStore:
    def __init__(self, configured=True):
        self.configured = configured
        self.saved: dict | None = None
        self.loaded = FakeWebdavEndpoint()

    def status(self):
        if not self.configured:
            return {"configured": False}
        return {
            "configured": True,
            "url": self.loaded.url,
            "username": self.loaded.username,
            "password_available": True,
        }

    def save(self, *, url, username, password):
        self.saved = {"url": url, "username": username, "password": password}
        self.configured = True
        return self.status()

    def load(self):
        if not self.configured:
            raise _credential_error("WEBDAV_NOT_CONFIGURED", "尚未配置 WebDAV")
        return self.loaded


def _credential_error(code: str, message: str):
    import webdav_credentials

    return webdav_credentials.WebdavCredentialError(code, message)


@dataclasses.dataclass(frozen=True)
class FakeSnapshot:
    path: Path
    snapshot_id: str
    manifest: dict


class FakeWebdavBackup(FakeBackup):
    """A backup engine that writes a real staging file and returns a result."""

    def create(self, target, *, password, cancel, progress):
        self.calls += 1
        self.gate.wait(2.0)
        if cancel.is_set():
            raise FakeBackupCancelled("synthetic backup cancelled")
        path = Path(target)
        path.write_bytes(b"synthetic-encrypted-snapshot")
        if progress is not None:
            progress({"stage": "verify", "done": 1, "total": 1, "message": "校验完成"})
        return FakeSnapshot(
            path=path,
            snapshot_id="a" * 32,
            manifest={"created_at": "2026-11-19T12:00:00+00:00"},
        )


class AiAwareWebdavBackup(FakeWebdavBackup):
    """Records the optional sealed AI section actually passed to the snapshot."""

    def __init__(self):
        super().__init__()
        self.ai_sections: list[dict | None] = []

    def create(self, target, *, password, cancel, progress, ai_portable=None):
        self.ai_sections.append(ai_portable)
        return super().create(
            target,
            password=password,
            cancel=cancel,
            progress=progress,
        )


def _portable_runtime(tmp_path: Path):
    """A synthetic archive identity for the host's portable-AI preparation."""
    db_path = tmp_path / "kindergarten.db"
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("CREATE TABLE local_profile (id TEXT)")
        connection.execute(
            "CREATE TABLE local_ai_state (profile_id TEXT, database_uuid TEXT)"
        )
        connection.execute("INSERT INTO local_profile VALUES (?)", ("p" * 32,))
        connection.execute(
            "INSERT INTO local_ai_state VALUES (?, ?)",
            ("p" * 32, "00000000-0000-0000-0000-000000000001"),
        )
        connection.commit()
    finally:
        connection.close()
    return SimpleNamespace(
        db_path=db_path, credential_root=tmp_path / "credentials"
    )


class FakeWebdavClient:
    instances: list["FakeWebdavClient"] = []

    def __init__(self, endpoint, *, versions=None):
        self.endpoint = endpoint
        self.versions = list(versions or [])
        self.uploads: list[dict] = []
        self.downloads: list[dict] = []
        self.collection_checks = 0
        self.connect_error = None
        self.upload_error = None
        self.download_error = None
        self.download_bytes = b"synthetic-downloaded-package"
        FakeWebdavClient.instances.append(self)

    def ensure_collection(self, timeout=None):
        self.collection_checks += 1
        if self.connect_error is not None:
            raise self.connect_error
        return {"ok": True, "created": False}

    def list_versions(self):
        if self.connect_error is not None:
            raise self.connect_error
        return self.versions

    def upload(self, path, snapshot_id, *, created_at=None, cancel=None, progress=None):
        if self.upload_error is not None:
            raise self.upload_error
        self.uploads.append(
            {
                "path": Path(path),
                "snapshot_id": snapshot_id,
                "created_at": created_at,
                "bytes": Path(path).read_bytes(),
            }
        )
        if progress is not None:
            progress({"stage": "upload", "done": 1, "total": 1, "message": "上传备份"})
        name = f"kgm-backup-20261119T120000Z-{snapshot_id}.kgmbackup"
        data = Path(path).read_bytes()
        if not any(item.name == name for item in self.versions):
            import webdav_backup

            self.versions.append(
                webdav_backup.WebdavVersion(
                    name=name, size=len(data), modified_at=None
                )
            )
        digest = hashlib.sha256(data).hexdigest()
        return FakeUpload(
            name=name,
            size=len(data),
            proof_kind="sha256",
            remote_sha256=digest,
            remote_size=len(data),
            proof_name=name,
        )

    def download(self, name, destination, *, fd=None, progress=None, cancel=None):
        if self.download_error is not None:
            raise self.download_error
        self.downloads.append({"name": name, "destination": Path(destination)})
        if fd is not None:
            with os.fdopen(fd, "wb") as sink:
                sink.write(self.download_bytes)
                sink.flush()
                os.fsync(sink.fileno())
        else:
            Path(destination).write_bytes(self.download_bytes)
        if progress is not None:
            progress({"stage": "download", "done": 1, "total": 1, "message": "下载备份"})
        return FakeDownload(
            name=name, size=len(self.download_bytes),
            sha256=hashlib.sha256(self.download_bytes).hexdigest(),
        )


def _safe_webdav_relation(_context):
    return {"verdict": "safe_same_source", "reason": "synthetic-wd2-fixture"}


def webdav_host(tmp_path: Path, *, store=None, client=None, backup=None):
    store = store or FakeWebdavStore()
    client = client or FakeWebdavClient(FakeWebdavEndpoint())
    backup = backup or FakeWebdavBackup()
    core = FakeCore()
    host = mh.MaintenanceHost(
        backup_service=backup,
        restore_core=core,
        webdav_store=store,
        webdav_client_factory=lambda _endpoint: client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=_safe_webdav_relation,
    )
    host.test_endpoint_fingerprint = mh.MaintenanceHost._endpoint_fingerprint(
        store.load()
    )
    # Explicitly inject the trusted relation verdict and establish the check
    # synchronously for legacy host behaviour tests; default production stays
    # blocked/unknown without a decider.
    try:
        host.webdav_list_versions()
    except Exception:  # noqa: BLE001 - tests that expect list failures adapt
        pass
    return host, backup, core, store, client


def test_webdav_config_is_connection_checked_before_saving(tmp_path):
    host, _backup, _core, store, client = webdav_host(tmp_path)
    result = host.save_webdav_config(
        url="HTTPS://Dav.Example:8443/backup",
        username="teacher",
        password="secret",
    )
    assert result["ok"] is True
    assert client.collection_checks == 1
    assert store.saved == {
        "url": "https://dav.example:8443/backup/",
        "username": "teacher",
        "password": "secret",
    }
    assert result["config"]["configured"] is True


def test_webdav_config_connect_failure_is_not_saved(tmp_path):
    import webdav_backup

    client = FakeWebdavClient(FakeWebdavEndpoint())
    client.connect_error = webdav_backup.WebdavError(
        "WEBDAV_AUTH_FAILED", "WebDAV 用户名或密码不正确，或没有访问权限"
    )
    host, _backup, _core, store, _client = webdav_host(tmp_path, client=client)
    with pytest.raises(mh.MaintenanceHostError) as caught:
        host.save_webdav_config(
            url="https://dav.example/backup/", username="teacher", password="wrong"
        )
    assert caught.value.code == "WEBDAV_AUTH_FAILED"
    assert store.saved is None


def test_manual_webdav_backup_forwards_only_an_explicit_ai_opt_in(tmp_path):
    backup = AiAwareWebdavBackup()
    backup.runtime = _portable_runtime(tmp_path)
    host, _backup, _core, _store, _client = webdav_host(
        tmp_path, backup=backup
    )
    first_marker = {"kind": "ai-config-v1", "format_version": 1}
    rotated_marker = {"kind": "ai-config-v1", "format_version": 1, "rotated": True}

    with patch(
        "app.local.ai_portable_backup.build_section",
        side_effect=[first_marker, rotated_marker],
    ) as build:
        host.start_webdav_backup(
            request_id="wd-ai-on",
            password="backup-pw",
            include_ai_config=True,
        )
        status = wait_phase(host, "wd-ai-on", {"completed", "error"})
        assert status["phase"] == "completed", status
        # The teacher rotates the provider key, then starts another point.
        host.start_webdav_backup(
            request_id="wd-ai-rotated",
            password="backup-pw",
            include_ai_config=True,
        )
        status = wait_phase(host, "wd-ai-rotated", {"completed", "error"})
    assert status["phase"] == "completed", status
    # Each snapshot gets the key as it existed at creation time, never the
    # section captured by the previous operation.
    assert backup.ai_sections == [first_marker, rotated_marker]
    assert build.call_count == 2
    assert build.call_args.kwargs["password"] == "backup-pw"
    assert build.call_args.kwargs["profile_id"] == "p" * 32

    # Without the opt-in the key is never read, even though it exists locally.
    with patch("app.local.ai_portable_backup.build_section") as build_off:
        host.start_webdav_backup(
            request_id="wd-ai-off",
            password="backup-pw",
            include_ai_config=False,
        )
        status = wait_phase(host, "wd-ai-off", {"completed", "error"})
    assert status["phase"] == "completed", status
    assert backup.ai_sections == [first_marker, rotated_marker, None]
    build_off.assert_not_called()


def test_webdav_list_versions_maps_display_dto(tmp_path):
    import webdav_backup

    client = FakeWebdavClient(FakeWebdavEndpoint())
    client.versions = [
        webdav_backup.WebdavVersion(
            name="kgm-backup-20261119T120000Z-" + "a" * 32 + ".kgmbackup",
            size=2048,
            modified_at="Wed, 19 Nov 2026 12:00:00 GMT",
        )
    ]
    host, _backup, _core, _store, _client = webdav_host(tmp_path, client=client)
    result = host.webdav_list_versions()
    assert result["versions"] == [
        {
            "name": "kgm-backup-20261119T120000Z-" + "a" * 32 + ".kgmbackup",
            "size": 2048,
            "modified_at": "Wed, 19 Nov 2026 12:00:00 GMT",
        }
    ]
    assert result["config"]["configured"] is True


def test_webdav_backup_password_or_explicit_plaintext_uploads(tmp_path):
    host, backup, _core, _store, client = webdav_host(tmp_path)
    # Neither a password nor an acknowledged plaintext upload is a refusal:
    # the teacher must make the choice explicitly.
    with pytest.raises(mh.MaintenanceHostError) as caught:
        host.start_webdav_backup(request_id="webdav-plain", password=None)
    assert caught.value.code == "PLAINTEXT_NOT_ACKNOWLEDGED"

    ref = host.start_webdav_backup(request_id="webdav-backup-1", password="pw")
    status = wait_phase(host, "webdav-backup-1", {"completed", "error"})
    assert status["phase"] == "completed"
    assert status["committed"] if "committed" in status else True
    assert "WebDAV 备份版本：" in status["protection"]["display_text"]
    assert backup.calls == 1
    assert len(client.uploads) == 1
    assert client.uploads[0]["bytes"]
    # The private upload staging is removed after the terminal state.
    work_root = tmp_path / "webdav-work"
    wait_no_matches(work_root, "webdav-backup-*")
    assert ref["operation_id"]

    # An explicitly acknowledged plaintext WebDAV package uploads too; the
    # relaxation is WebDAV-only and the acknowledgement stays mandatory.
    ref_plain = host.start_webdav_backup(
        request_id="webdav-backup-plain", password=None, explicit_plaintext=True
    )
    status_plain = wait_phase(host, "webdav-backup-plain", {"completed", "error"})
    assert status_plain["phase"] == "completed"
    assert backup.calls == 2
    assert len(client.uploads) == 2
    assert ref_plain["operation_id"]


def test_webdav_backup_error_maps_message_and_keeps_no_staging(tmp_path):
    import webdav_backup

    client = FakeWebdavClient(FakeWebdavEndpoint())
    client.upload_error = webdav_backup.WebdavError(
        "WEBDAV_CONNECT_FAILED", "无法连接 WebDAV 服务器"
    )
    host, _backup, _core, _store, _client = webdav_host(tmp_path, client=client)
    host.start_webdav_backup(request_id="webdav-backup-2", password="pw")
    status = wait_phase(host, "webdav-backup-2", {"error"})
    assert status["error"]["code"] == "WEBDAV_CONNECT_FAILED"
    assert status["error"]["committed"] is False
    assert "无法连接 WebDAV 服务器" in status["error"]["message"]
    wait_no_matches(tmp_path / "webdav-work", "webdav-backup-*")


def test_webdav_backup_without_size_confirmation_is_honest(tmp_path):
    class UnverifiedClient(FakeWebdavClient):
        def upload(self, *args, **kwargs):
            return dataclasses.replace(
                super().upload(*args, **kwargs), verified=False
            )

    client = UnverifiedClient(FakeWebdavEndpoint())
    host, _backup, _core, _store, _client = webdav_host(tmp_path, client=client)
    host.start_webdav_backup(request_id="webdav-unverified", password="pw")
    status = wait_phase(host, "webdav-unverified", {"completed"})
    notice = status["protection"]["display_text"]
    assert "WebDAV 备份已发布" in notice
    assert "未提供大小核对" in notice
    assert "备份版本：" not in notice


def test_webdav_download_registers_managed_selection_and_sweeps(tmp_path):
    host, _backup, core, _store, client = webdav_host(tmp_path)
    first = host.start_webdav_download(
        request_id="webdav-download-1",
        version_name="kgm-backup-20261119T120000Z-" + "b" * 32 + ".kgmbackup",
        endpoint_fingerprint=host.test_endpoint_fingerprint,
    )
    status = wait_phase(host, "webdav-download-1", {"downloaded"})
    selection = status["selection"]
    assert selection["encrypted"] is True
    assert selection["display_name"].endswith(".kgmbackup")
    first_path = Path(client.downloads[0]["destination"])
    # The handed-to-panel package survives the download worker's own sweep.
    assert first_path.is_file()
    assert first["operation_id"]

    # Choosing another version replaces the previous handed-out staging.
    host.start_webdav_download(
        request_id="webdav-download-2",
        version_name="kgm-backup-20261119T120100Z-" + "c" * 32 + ".kgmbackup",
        endpoint_fingerprint=host.test_endpoint_fingerprint,
    )
    second_status = wait_phase(host, "webdav-download-2", {"downloaded"})
    assert not first_path.exists()
    second_selection = second_status["selection"]
    second_path = Path(client.downloads[1]["destination"])
    assert second_path.is_file()

    # A verify operation references the second selection: sweep keeps it.
    core.preview_error = _restore_error("RESTORE_VERIFY_FAILED", "校验失败")
    host.start_restore_verify(
        request_id="webdav-verify-1",
        selection_id=second_selection["selection_id"],
        password="pw",
    )
    wait_phase(host, "webdav-verify-1", {"error"})
    # Terminal verify released the managed staging package (in the worker's
    # finally, which may trail the phase transition).
    wait_absent(second_path)


def _restore_error(code: str, message: str):
    import app.local.restore_types as restore_types

    return restore_types.RestoreFailure(code=code, phase="preview", message=message)


def test_webdav_download_cancel_cleans_staging(tmp_path):
    import webdav_backup

    class SlowClient(FakeWebdavClient):
        def download(self, name, destination, *, fd=None, progress=None, cancel=None):
            if fd is not None:
                os.close(fd)
            raise webdav_backup.WebdavCancelled()

    client = SlowClient(FakeWebdavEndpoint())
    host, _backup, _core, _store, _client = webdav_host(tmp_path, client=client)
    host.start_webdav_download(
        request_id="webdav-download-cancel",
        version_name="kgm-backup-20261119T120000Z-" + "d" * 32 + ".kgmbackup",
        endpoint_fingerprint=host.test_endpoint_fingerprint,
    )
    status = wait_phase(host, "webdav-download-cancel", {"cancelled"})
    assert status["phase"] == "cancelled"
    wait_no_matches(tmp_path / "webdav-work", "webdav-download-*")


def test_webdav_operations_refuse_unavailable_store(tmp_path):
    store = FakeWebdavStore()
    host, _backup, _core, _store, _client = webdav_host(tmp_path, store=store)
    host.webdav_store = None
    with pytest.raises(mh.MaintenanceHostError) as caught:
        host.webdav_list_versions()
    assert caught.value.code == "WEBDAV_UNAVAILABLE"
    assert host.webdav_config() == {
        "available": False,
        "config": {"configured": False},
    }


def test_webdav_wrong_password_keeps_package_for_retry(tmp_path):
    host, _backup, core, _store, client = webdav_host(tmp_path)
    host.start_webdav_download(
        request_id="webdav-download-retry",
        version_name="kgm-backup-20261119T120000Z-" + "e" * 32 + ".kgmbackup",
        endpoint_fingerprint=host.test_endpoint_fingerprint,
    )
    status = wait_phase(host, "webdav-download-retry", {"downloaded"})
    selection_id = status["selection"]["selection_id"]
    package = Path(client.downloads[0]["destination"])

    core.preview_error = _restore_error("WRONG_PASSWORD", "密码不正确")
    host.start_restore_verify(
        request_id="webdav-verify-wrong",
        selection_id=selection_id,
        password="wrong",
    )
    password_status = wait_phase(host, "webdav-verify-wrong", {"password"})
    assert password_status["error"]["code"] == "WRONG_PASSWORD"
    # The core retired the failed operation; the downloaded package must stay
    # so the same selection can be retried with the correct password.
    assert package.is_file()

    core.preview_error = None
    host.start_restore_verify(
        request_id="webdav-verify-right",
        selection_id=selection_id,
        password="right",
    )
    preview = wait_phase(host, "webdav-verify-right", {"preview"})
    assert preview["phase"] == "preview"
    assert package.is_file()

    host.confirm_restore(
        request_id="webdav-confirm-right",
        operation_id=preview["operation_id"],
        generation=preview["generation"],
        confirmation_token=preview["preview"]["preview_id"],
    )
    completed = wait_phase(host, "webdav-confirm-right", {"completed", "error"})
    assert completed["phase"] == "completed"
    # After the terminal restore the managed staging package is removed.
    wait_absent(package)
    assert host.release_webdav_selection(selection_id) == {"released": False}


def test_webdav_download_rejects_stale_endpoint_fingerprint(tmp_path):
    host, _backup, _core, _store, _client = webdav_host(tmp_path)
    with pytest.raises(mh.MaintenanceHostError) as caught:
        host.start_webdav_download(
            request_id="webdav-stale",
            version_name="kgm-backup-20261119T120000Z-" + "f" * 32 + ".kgmbackup",
            endpoint_fingerprint="stale-fingerprint",
        )
    assert caught.value.code == "WEBDAV_ENDPOINT_CHANGED"
    assert host.query({"request_id": "webdav-stale"})["status"]["phase"] == "error"


def test_webdav_config_change_is_refused_during_active_operation(tmp_path):
    host, _backup, _core, _store, client = webdav_host(tmp_path)
    client.upload_error = None
    # Hold the backup worker inside the snapshot engine.
    host.backup_service.gate.clear()
    host.start_webdav_backup(request_id="webdav-busy", password="pw")
    with pytest.raises(mh.MaintenanceHostError) as caught:
        host.save_webdav_config(
            url="https://other.example/dav/", username="u", password="p"
        )
    assert caught.value.code == "WEBDAV_BUSY"
    host.backup_service.gate.set()
    wait_phase(host, "webdav-busy", {"completed", "error"})


def test_webdav_operation_uses_captured_endpoint_not_later_config(tmp_path):
    captured: list = []

    class RecordingClient(FakeWebdavClient):
        def __init__(self, endpoint):
            super().__init__(endpoint)
            captured.append(endpoint)

    store = FakeWebdavStore()
    client = RecordingClient(store.load())
    host = mh.MaintenanceHost(
        backup_service=FakeWebdavBackup(),
        restore_core=FakeCore(),
        webdav_store=store,
        webdav_client_factory=lambda endpoint: captured.append(endpoint) or client,
        webdav_work_root=tmp_path / "webdav-work",
        webdav_relation_decider=_safe_webdav_relation,
    )
    original = store.load()
    host.webdav_list_versions()
    host.backup_service.gate.clear()
    host.start_webdav_backup(request_id="webdav-capture", password="pw")
    # The teacher changes the endpoint while the snapshot/upload is running.
    store.loaded = FakeWebdavEndpoint(url="https://changed.example/dav/")
    host.backup_service.gate.set()
    wait_phase(host, "webdav-capture", {"completed", "error"})
    assert captured[0] is original
    assert all(endpoint.url != "https://changed.example/dav/" for endpoint in captured)
