"""Bounded exit/switch diagnostics and trusted startup-stage regressions."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import update_helper
import update_install
import update_paths
from update_identity import AppIdentity

from test_update_cleanup import CURRENT_REV, _package_and_metadata


def test_rename_retry_bounds_windows_conflicts_to_five_seconds(monkeypatch):
    clock_ms = [0]
    monkeypatch.setattr(
        update_helper.time, "monotonic", lambda: clock_ms[0] / 1000.0
    )

    def fake_sleep(seconds: float) -> None:
        clock_ms[0] += int(round(seconds * 1000))

    monkeypatch.setattr(update_helper.time, "sleep", fake_sleep)

    class FailingRename:
        def __init__(self, error: OSError):
            self.error = error
            self.calls = 0

        def rename(self, target):
            self.calls += 1
            raise self.error

    for winerror in (5, 32, 33):
        clock_ms[0] = 0
        error = OSError(13, "sharing/access conflict")
        error.winerror = winerror
        source = FailingRename(error)
        with pytest.raises(OSError) as caught:
            update_helper._rename_with_retry(source, Path("target"))
        assert caught.value is error
        assert source.calls == getattr(error, "_kgm_attempts")
        assert source.calls == 101
        assert getattr(error, "_kgm_elapsed_ms") == 5000

    # Pure errno 5/32/33 is not a Windows winerror namespace and keeps the
    # original two-second bound.
    for pure_errno in (5, 32, 33):
        clock_ms[0] = 0
        error = OSError(pure_errno, "pure errno is not winerror")
        error.winerror = None
        assert update_helper._is_retryable_rename_conflict(error) is False
        source = FailingRename(error)
        with pytest.raises(OSError) as caught:
            update_helper._rename_with_retry(source, Path("target"))
        assert caught.value is error
        assert getattr(error, "_kgm_attempts") == 41
        assert getattr(error, "_kgm_elapsed_ms") == 2000

    clock_ms[0] = 0
    other = OSError(2, "unrelated")
    other.winerror = None
    source = FailingRename(other)
    with pytest.raises(OSError) as caught:
        update_helper._rename_with_retry(source, Path("target"))
    assert caught.value is other
    assert getattr(other, "_kgm_attempts") == 41
    assert getattr(other, "_kgm_elapsed_ms") == 2000


def _trusted_diagnostic_plan(tmp_path: Path, monkeypatch):
    root = tmp_path / "managed"
    program = root / "program"
    app = program / "app"
    staging = root / "staging"
    data = root / "data"
    credential = root / "credentials"
    for directory in (app / "_internal", staging, data, credential):
        directory.mkdir(parents=True, exist_ok=True)
    raw, metadata, _source, manifest = _package_and_metadata(root / "source")
    archive = root / "source" / "package.zip"
    assert archive.read_bytes() == raw
    target = AppIdentity(
        app_id=manifest.app_id,
        app_name="KindergartenManager",
        channel=manifest.channel,
        version=manifest.version,
        build_id=manifest.build_id,
        package_format=manifest.package_format,
        platform=manifest.platform,
        arch=manifest.arch,
        python="3.14.10",
        database_revision=manifest.database_revision,
    )
    (app / "KindergartenManager.exe").write_bytes(b"MZ synthetic exe")
    (app / "_internal" / "build_identity.json").write_text(
        json.dumps(target.as_dict(), ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    current = AppIdentity(
        app_id="kindergarten-manager-next",
        app_name="KindergartenManager",
        channel="stable",
        version="0.1.0",
        build_id="00000000-0000-4000-8000-000000000001",
        package_format="pyinstaller-onedir-zip-v1",
        platform="windows",
        arch="x64",
        python="3.14.10",
        database_revision=CURRENT_REV,
    )
    plan = update_install.build_install_plan(
        identity=current,
        manifest=manifest,
        metadata_raw=metadata,
        staging_dir=staging,
        package_zip=archive,
        data_dir=data,
        credential_root=credential,
        install_root=program,
        app_dir=app,
        helper_command=[str(program / "updater" / "KindergartenManagerUpdater.exe")],
        test_only=True,
    )
    update_install.write_authorization(
        plan,
        state="authorized",
        close_request_id="diagnostic",
        close_generation=1,
    )
    monkeypatch.setenv("KGM_UPDATE_PLAN_FILE", str(plan.plan_path))
    monkeypatch.setenv(update_install.READY_ENV, str(plan.ready_path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "KindergartenManager.exe"))
    monkeypatch.setattr(
        update_paths, "resolve_install_root", lambda _app: program
    )
    return plan, app


def test_startup_stage_requires_managed_trusted_plan_and_bounded_enum(
    tmp_path, monkeypatch
):
    plan, app = _trusted_diagnostic_plan(tmp_path, monkeypatch)
    stage_file = Path(plan.state_dir) / update_install.STARTUP_STAGE_FILE_NAME
    assert not stage_file.exists()

    update_install.record_startup_stage_from_env("invalid-stage")
    assert not stage_file.exists()
    update_install.record_startup_stage_from_env("window_create")
    assert stage_file.is_file()
    assert json.loads(stage_file.read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "stage": "window_create",
    }
    rendered = stage_file.read_text(encoding="utf-8")
    assert str(tmp_path) not in rendered
    assert plan.plan_id not in rendered
    assert plan.nonce not in rendered
    assert update_install.read_startup_stage(plan) == "window_create"

    # READY_ENV must be present and exactly this plan's ready path.
    stage_file.unlink()
    monkeypatch.delenv(update_install.READY_ENV)
    update_install.record_startup_stage_from_env("window_start")
    assert not stage_file.exists()
    monkeypatch.setenv(
        update_install.READY_ENV, str(Path(plan.state_dir) / "other-ready.json")
    )
    update_install.record_startup_stage_from_env("window_start")
    assert not stage_file.exists()
    monkeypatch.setenv(update_install.READY_ENV, str(plan.ready_path))

    # A fresh ordinary/untrusted run has no side effect.
    monkeypatch.delenv("KGM_UPDATE_PLAN_FILE", raising=False)
    update_install.record_startup_stage_from_env("window_start")
    assert not stage_file.exists()

    # An arbitrary env path, non-frozen process, mismatched authorization or
    # identity, or linked stage file all refuse without writing.
    monkeypatch.setenv("KGM_UPDATE_PLAN_FILE", str(tmp_path / "outside" / "install-plan.json"))
    update_install.record_startup_stage_from_env("window_start")
    assert not stage_file.exists()
    monkeypatch.setenv("KGM_UPDATE_PLAN_FILE", str(plan.plan_path))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    update_install.record_startup_stage_from_env("window_start")
    assert not stage_file.exists()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    update_install.write_authorization(
        plan,
        state="revoked",
        close_request_id="diagnostic",
        close_generation=None,
    )
    update_install.record_startup_stage_from_env("window_start")
    assert not stage_file.exists()
    update_install.write_authorization(
        plan,
        state="authorized",
        close_request_id="diagnostic",
        close_generation=1,
    )
    identity_path = app / "_internal" / "build_identity.json"
    original_identity = identity_path.read_bytes()
    identity = json.loads(original_identity.decode("utf-8"))
    identity["version"] = "9.9.9"
    identity_path.write_text(json.dumps(identity), encoding="utf-8")
    update_install.record_startup_stage_from_env("window_start")
    assert not stage_file.exists()
    identity_path.write_bytes(original_identity)

    # Malformed or unknown stage files are never read as evidence.
    stage_file.write_text(
        json.dumps({"schema_version": 1, "stage": "not-allowed"}), encoding="utf-8"
    )
    assert update_install.read_startup_stage(plan) is None
    stage_file.write_text(
        json.dumps({"schema_version": 1, "stage": "window_start", "extra": "x"}),
        encoding="utf-8",
    )
    assert update_install.read_startup_stage(plan) is None
    stage_file.write_text("{broken", encoding="utf-8")
    assert update_install.read_startup_stage(plan) is None
    # A plan that already has an install result must not be overwritten by a
    # stale environment variable left in a later ordinary launch.
    stage_file.unlink()
    plan.result_path.write_text("{}", encoding="utf-8")
    update_install.record_startup_stage_from_env("ready_confirmed")
    assert not stage_file.exists()
    plan.result_path.unlink()

    update_install.record_startup_stage_from_env("ready_confirmed")
    assert update_install.read_startup_stage(plan) == "ready_confirmed"


def test_helper_action_diagnostics_are_bounded_numeric_only():
    error = OSError(13, "sensitive /path/secret")
    error.winerror = 32
    fields = update_helper._action_failure_fields(
        "rename_old", error, attempts=4, elapsed_ms=120
    )
    assert fields == {
        "action": "rename_old",
        "attempts": 4,
        "elapsed_ms": 120,
        "winerror": 32,
        "errno": 13,
    }
    rendered = json.dumps(fields)
    assert "sensitive" not in rendered
    assert "/path/secret" not in rendered
    assert update_helper._helper_self_metadata()["helper_sha256"]
