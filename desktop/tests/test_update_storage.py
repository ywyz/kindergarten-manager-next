"""C1 storage scan/cleanup regressions: stale failures, orphan proofs, backups."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import d1_host_api
import update_cleanup
import update_install
import update_manifest
import update_process
import update_service
from update_identity import AppIdentity
from update_manifest import canonical_json
from update_trust import ReleaseSource

PRE = "0.1.0"
PRE_REV = "rev1"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _key_and_source() -> tuple[Ed25519PrivateKey, ReleaseSource]:
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    source = ReleaseSource(
        origin="https://updates.example.test",
        metadata_path="/stable/windows-x64/manifest.json",
        public_keys={"test-key": public},
        channel="stable",
    )
    return key, source


def _package(
    root: Path,
    *,
    key: Ed25519PrivateKey,
    source: ReleaseSource,
    version: str,
    build_id: str | None = None,
    database_revision: str = "rev2",
    supported=("rev1", "rev2"),
) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    build_id = build_id or str(uuid.uuid4())
    package_root = "KindergartenManager"
    files = {
        "KindergartenManager.exe": b"MZ synthetic exe",
        "_internal/frontend/d1.html": b"<!doctype html><title>test</title>",
        "_internal/migrations_local/env.py": b"# synthetic migration\n",
        "_internal/build_identity.json": json.dumps(
            {
                "app_id": "kindergarten-manager-next",
                "app_name": "KindergartenManager",
                "channel": "stable",
                "version": version,
                "build_id": build_id,
                "package_format": "pyinstaller-onedir-zip-v1",
                "platform": "windows",
                "arch": "x64",
                "python": "3.14.10",
                "database_revision": database_revision,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8"),
    }
    files["_internal/app/assets/word_templates/daily_plan.docx"] = b"PK template"
    entries = [
        {"path": name, "size": len(data), "sha256": _sha(data)}
        for name, data in sorted(files.items())
    ]
    files["_internal/package_manifest.json"] = json.dumps(
        {
            "schema_version": 1,
            "app_id": "kindergarten-manager-next",
            "app_name": package_root,
            "channel": "stable",
            "version": version,
            "build_id": build_id,
            "package_format": "pyinstaller-onedir-zip-v1",
            "platform": "windows",
            "arch": "x64",
            "database_revision": database_revision,
            "files": entries,
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    archive = root / "package.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(files.items()):
            zf.writestr(f"{package_root}/{name}", data)
    raw = archive.read_bytes()
    payload = {
        "app_id": "kindergarten-manager-next",
        "channel": "stable",
        "version": version,
        "build_id": build_id,
        "platform": "windows",
        "arch": "x64",
        "package_format": "pyinstaller-onedir-zip-v1",
        "package_root": package_root,
        "executable": "KindergartenManager.exe",
        "package_url": "/releases/package.zip",
        "package_size": len(raw),
        "package_sha256": _sha(raw),
        "database_revision": database_revision,
        "supported_source_revisions": list(supported),
        "release_notes": "synthetic",
        "published_at": "2026-01-01T00:00:00Z",
    }
    signature = key.sign(canonical_json(payload))
    metadata = json.dumps(
        {
            "schema_version": 1,
            "key_id": "test-key",
            "payload": payload,
            "signature": base64.b64encode(signature).decode("ascii"),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    manifest = update_manifest.parse_signed_manifest(
        metadata, source, PRE, PRE_REV
    )
    return {
        "raw": raw,
        "metadata": metadata,
        "manifest": manifest,
        "version": version,
        "build_id": build_id,
        "database_revision": database_revision,
    }


def _identity(version: str, build_id: str, database_revision: str) -> AppIdentity:
    return AppIdentity(
        app_id="kindergarten-manager-next",
        app_name="KindergartenManager",
        channel="stable",
        version=version,
        build_id=build_id,
        package_format="pyinstaller-onedir-zip-v1",
        platform="windows",
        arch="x64",
        python="3.14.10",
        database_revision=database_revision,
    )


def _target_identity(package: dict) -> AppIdentity:
    manifest = package["manifest"]
    return _identity(
        manifest.version, manifest.build_id, manifest.database_revision
    )


def _pre_identity() -> AppIdentity:
    return _identity(PRE, str(uuid.uuid4()), PRE_REV)


def _make_plan(
    root: Path,
    *,
    package: dict,
    identity: AppIdentity,
    download_id: str,
    extract: bool = True,
) -> tuple[update_install.InstallPlan, Path, Path, Path]:
    program = root / "program"
    staging = program / "updates" / "staging"
    candidate = staging / download_id
    candidate.mkdir(parents=True, exist_ok=True)
    archive = candidate / "package.zip"
    archive.write_bytes(package["raw"])
    if extract:
        update_manifest.verify_package_zip(archive, package["manifest"], candidate)
    data = root / "data"
    credential = root / "credentials"
    data.mkdir(parents=True, exist_ok=True)
    credential.mkdir(parents=True, exist_ok=True)
    plan = update_install.build_install_plan(
        identity=identity,
        manifest=package["manifest"],
        metadata_raw=package["metadata"],
        staging_dir=candidate,
        package_zip=archive,
        data_dir=data,
        credential_root=credential,
        install_root=program,
        app_dir=program / "app",
        helper_command=[str(program / "updater" / "KindergartenManagerUpdater.exe")],
        test_only=True,
    )
    return plan, candidate, data, credential


def _success_receipt(plan: update_install.InstallPlan) -> dict:
    return {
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
        "pid": 4321,
        "creation_time": 134000000000000000,
    }


def _write_result(
    plan: update_install.InstallPlan,
    status: str,
    code: str | None,
    updated_at: str,
    **extra,
) -> None:
    value = {
        "schema_version": update_install.RESULT_SCHEMA,
        "plan_id": plan.plan_id,
        "nonce": plan.nonce,
        "status": status,
        "code": code,
        "updated_at": updated_at,
    }
    value.update(extra)
    plan.result_path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )


def _write_success(
    plan: update_install.InstallPlan, updated_at: str
) -> None:
    _write_result(
        plan,
        "success",
        None,
        updated_at,
        receipt=_success_receipt(plan),
    )




def _set_old_mtime(path: Path, timestamp: float) -> None:
    if path.is_file():
        os.utime(path, (timestamp, timestamp))
        return
    for dirpath, dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames:
            os.utime(Path(dirpath) / name, (timestamp, timestamp))
        for name in dirnames:
            os.utime(Path(dirpath) / name, (timestamp, timestamp))
    os.utime(path, (timestamp, timestamp))


def _tree_bytes(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            total += (Path(dirpath) / name).stat().st_size
    return total


def _scan(fixture, **overrides):
    values = {
        "install_root": fixture["program"],
        "source": fixture["source"],
        "data_dir": fixture["data"],
        "credential_root": fixture["credential"],
    }
    if fixture.get("actual_identity") is not None:
        values["current_identity"] = fixture["actual_identity"]
    values.update(overrides)
    return update_cleanup.scan_update_storage(**values)


def _clean(fixture, **overrides):
    values = {
        "install_root": fixture["program"],
        "source": fixture["source"],
        "data_dir": fixture["data"],
        "credential_root": fixture["credential"],
    }
    if fixture.get("actual_identity") is not None:
        values["current_identity"] = fixture["actual_identity"]
    values.update(overrides)
    return update_cleanup.cleanup_update_storage(**values)


def _failed_resolved_fixture(root: Path):
    key, source = _key_and_source()
    failed_package = _package(root, key=key, source=source, version="0.2.0")
    success_package = _package(
        root,
        key=key,
        source=source,
        version="0.3.0",
        database_revision="rev3",
        supported=("rev1", "rev2"),
    )
    now = datetime(2026, 6, 20, 12, 0, tzinfo=timezone.utc)
    old = (now - timedelta(days=8)).timestamp()
    old_iso = (now - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    failed_plan, failed_candidate, data, credential = _make_plan(
        root,
        package=failed_package,
        identity=_pre_identity(),
        download_id="a" * 24,
    )
    (failed_candidate / "failure.json").write_text(
        json.dumps(
            {
                "code": "INSTALL_PACKAGE_INVALID",
                "message": "synthetic failure",
                "utc": old_iso,
            }
        ),
        encoding="utf-8",
    )
    _write_result(failed_plan, "failed", "INSTALL_PACKAGE_INVALID", old_iso)
    success_plan, success_candidate, _, _ = _make_plan(
        root,
        package=success_package,
        identity=_pre_identity(),
        download_id="b" * 24,
    )
    _write_success(
        success_plan,
        (now - timedelta(days=7, hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    shutil.rmtree(success_candidate)
    actual_identity = _target_identity(success_package)
    internal = root / "program" / "app" / "_internal"
    internal.mkdir(parents=True, exist_ok=True)
    (internal / "build_identity.json").write_text(
        json.dumps(actual_identity.as_dict(), ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    _set_old_mtime(failed_candidate, old)
    return {
        "root": root,
        "program": root / "program",
        "source": source,
        "data": data,
        "credential": credential,
        "now": now,
        "old": old,
        "failed_plan": failed_plan,
        "failed_candidate": failed_candidate,
        "failed_package": failed_package,
        "success_plan": success_plan,
        "success_package": success_package,
        "actual_identity": actual_identity,
    }


def test_scan_is_read_only_and_reports_retained_cache_bytes(tmp_path):
    key, source = _key_and_source()
    package = _package(tmp_path, key=key, source=source, version="0.2.0")
    plan, candidate, data, credential = _make_plan(
        tmp_path,
        package=package,
        identity=_pre_identity(),
        download_id="a" * 24,
    )
    _write_success(plan, "2026-06-01T00:00:00Z")
    retained = tmp_path / "program" / "updates" / "staging" / ("b" * 24)
    retained.mkdir(parents=True)
    (retained / "unknown.dat").write_bytes(b"x" * 123)
    fixture = {
        "program": tmp_path / "program",
        "source": source,
        "data": data,
        "credential": credential,
    }
    before_candidate = _tree_bytes(candidate)
    before_total = before_candidate + 123
    summary = _scan(fixture, now=datetime(2026, 6, 20, tzinfo=timezone.utc))
    assert summary["busy"] is False
    assert summary["failed"] is False
    assert summary["total_count"] == 2
    assert summary["total_bytes"] == before_total
    assert summary["cleanable_count"] == 1
    assert summary["cleanable_bytes"] == before_candidate
    assert summary["cleaned_count"] == 0
    assert summary["cleaned_bytes"] == 0
    assert summary["retained_count"] == 1
    assert summary["cache"]["total_bytes"] == before_total
    assert summary["backups"]["total_count"] == 0
    assert candidate.is_dir()
    assert not (tmp_path / "program" / "updates" / "tree-proofs").exists()
    assert "a" * 24 not in json.dumps(summary)


def test_cleanup_reports_cleaned_bytes_and_keeps_unknown_retained(tmp_path):
    key, source = _key_and_source()
    package = _package(tmp_path, key=key, source=source, version="0.2.0")
    plan, candidate, data, credential = _make_plan(
        tmp_path,
        package=package,
        identity=_pre_identity(),
        download_id="a" * 24,
    )
    _write_success(plan, "2026-06-01T00:00:00Z")
    retained = tmp_path / "program" / "updates" / "staging" / ("b" * 24)
    retained.mkdir(parents=True)
    (retained / "unknown.dat").write_bytes(b"x" * 77)
    before = _tree_bytes(candidate)
    fixture = {
        "program": tmp_path / "program",
        "source": source,
        "data": data,
        "credential": credential,
    }
    summary = _clean(fixture, now=datetime(2026, 6, 20, tzinfo=timezone.utc))
    assert summary["cleaned_count"] == 1
    assert summary["cleaned_bytes"] == before
    assert summary["cleanable_count"] == 1
    assert summary["retained_count"] == 1
    assert not candidate.exists()
    assert (retained / "unknown.dat").read_bytes() == b"x" * 77
    proof = (
        tmp_path
        / "program"
        / "updates"
        / "tree-proofs"
        / f"{package['manifest'].package_sha256}.json"
    )
    assert proof.is_file()
    assert str(tmp_path) not in proof.read_text(encoding="utf-8")


def test_stale_resolved_failed_staging_is_cleaned_after_seven_days(tmp_path):
    fixture = _failed_resolved_fixture(tmp_path / "cleaned")
    summary = _clean(fixture)
    assert summary["failed"] is False
    assert summary["cleaned_count"] == 1
    assert summary["cleaned_bytes"] > 0
    assert not fixture["failed_candidate"].exists()


@pytest.mark.parametrize(
    "damage",
    [
        "boundary",
        "fresh",
        "future",
        "unresolved",
        "wrong-current",
        "unsafe-phase",
        "unknown",
        "revoked",
    ],
)
def test_failed_staging_cleanup_rejections_keep_scene(tmp_path, damage):
    fixture = _failed_resolved_fixture(tmp_path / damage)
    now = fixture["now"]
    if damage == "boundary":
        now = fixture["now"] - timedelta(days=1)
    elif damage == "fresh":
        _set_old_mtime(fixture["failed_candidate"], fixture["now"].timestamp())
    elif damage == "future":
        _set_old_mtime(
            fixture["failed_candidate"],
            (fixture["now"] + timedelta(hours=1)).timestamp(),
        )
    elif damage == "unresolved":
        fixture["success_plan"].result_path.unlink()
    elif damage == "wrong-current":
        identity_path = (
            fixture["root"]
            / "program"
            / "app"
            / "_internal"
            / "build_identity.json"
        )
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        identity["version"] = "0.2.0"
        identity_path.write_text(json.dumps(identity), encoding="utf-8")
    elif damage == "unsafe-phase":
        update_install._append_phase(fixture["failed_plan"], "old_app_backed_up")
    elif damage == "unknown":
        _write_result(
            fixture["failed_plan"],
            "unknown",
            "INSTALL_PROCESS_EXITED",
            (fixture["now"] - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    elif damage == "revoked":
        _write_result(
            fixture["failed_plan"],
            "revoked",
            "INSTALL_AUTHORIZATION_REVOKED",
            (fixture["now"] - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    summary = _clean(fixture, now=now)
    assert summary["cleaned_count"] == 0
    assert fixture["failed_candidate"].is_dir()


def test_orphan_cache_uses_historical_same_package_signature(tmp_path):
    key, source = _key_and_source()
    package = _package(tmp_path / "pkg", key=key, source=source, version="0.2.0")
    historical_plan, historical_candidate, data, credential = _make_plan(
        tmp_path,
        package=package,
        identity=_pre_identity(),
        download_id="a" * 24,
    )
    _write_success(historical_plan, "2026-06-01T00:00:00Z")
    shutil.rmtree(historical_candidate)
    orphan = tmp_path / "program" / "updates" / "staging" / ("c" * 24)
    orphan.mkdir(parents=True)
    (orphan / "package.zip").write_bytes(package["raw"])
    update_manifest.verify_package_zip(
        orphan / "package.zip", package["manifest"], orphan
    )
    now = datetime(2026, 6, 20, 12, 0, tzinfo=timezone.utc)
    _set_old_mtime(orphan, (now - timedelta(days=8)).timestamp())
    fixture = {
        "program": tmp_path / "program",
        "source": source,
        "data": data,
        "credential": credential,
    }
    summary = _clean(fixture, now=now)
    assert summary["cleaned_count"] == 1
    assert not orphan.exists()


def test_orphan_without_proof_is_kept_and_download_proof_enables_cleanup(tmp_path):
    key, source = _key_and_source()
    package = _package(tmp_path / "pkg", key=key, source=source, version="0.2.0")
    program = tmp_path / "program"
    orphan_without = program / "updates" / "staging" / ("d" * 24)
    orphan_without.mkdir(parents=True)
    (orphan_without / "package.zip").write_bytes(package["raw"])
    update_manifest.verify_package_zip(
        orphan_without / "package.zip", package["manifest"], orphan_without
    )
    orphan_with = program / "updates" / "staging" / ("e" * 24)
    orphan_with.mkdir(parents=True)
    (orphan_with / "package.zip").write_bytes(package["raw"])
    update_manifest.verify_package_zip(
        orphan_with / "package.zip", package["manifest"], orphan_with
    )
    now = datetime(2026, 6, 20, 12, 0, tzinfo=timezone.utc)
    old = (now - timedelta(days=8)).timestamp()
    _set_old_mtime(orphan_without, old)
    _set_old_mtime(orphan_with, old)
    assert update_cleanup.save_verified_download_proof(
        install_root=program,
        download_id="e" * 24,
        metadata_raw=package["metadata"],
        source=source,
    )
    data = tmp_path / "data"
    credential = tmp_path / "credentials"
    data.mkdir()
    credential.mkdir()
    fixture = {
        "program": program,
        "source": source,
        "data": data,
        "credential": credential,
    }
    stats = _scan(fixture, now=now)
    assert stats["cleanable_count"] == 1
    assert stats["total_count"] == 2
    assert orphan_with.is_dir()
    assert not (program / "updates" / "tree-proofs").exists()
    summary = _clean(fixture, now=now)
    assert summary["cleaned_count"] == 1
    assert orphan_without.is_dir()
    assert not orphan_with.exists()


def _backup_fixture(root: Path, *, backups: int = 2, tie: bool = False):
    key, source = _key_and_source()
    package_a = _package(
        root / "pkg-a",
        key=key,
        source=source,
        version="0.2.0",
        database_revision="rev2",
    )
    identity_a = _target_identity(package_a)
    plan_o, candidate_o, data, credential = _make_plan(
        root,
        package=package_a,
        identity=_pre_identity(),
        download_id="a" * 24,
    )
    _write_success(plan_o, "2026-06-01T00:00:00Z")
    program = root / "program"
    plans = []
    for index in range(backups):
        package_b = _package(
            root / f"pkg-b{index}",
            key=key,
            source=source,
            version=f"0.3.{index}",
            database_revision="rev3",
            supported=("rev1", "rev2"),
        )
        plan_p, candidate_p, _, _ = _make_plan(
            root,
            package=package_b,
            identity=identity_a,
            download_id=f"{index + 1:x}" * 24,
        )
        backup_dir = program / "backups" / plan_p.plan_id
        backup_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(candidate_o / "KindergartenManager", backup_dir)
        shutil.rmtree(candidate_p)
        updated_at = (
            "2026-06-02T00:00:00Z"
            if tie
            else f"2026-06-0{3 + index}T00:00:00Z"
        )
        _write_success(plan_p, updated_at)
        plans.append(plan_p)
    return {
        "program": program,
        "source": source,
        "data": data,
        "credential": credential,
        "now": datetime(2026, 6, 20, 12, 0, tzinfo=timezone.utc),
        "plan_o": plan_o,
        "candidate_o": candidate_o,
        "package_a": package_a,
        "identity_a": identity_a,
        "plans": plans,
        "backup_dirs": [program / "backups" / plan.plan_id for plan in plans],
    }


def _backup_history_snapshot(fixture):
    paths = [
        fixture["plan_o"].plan_path,
        fixture["plan_o"].result_path,
    ]
    for plan in fixture["plans"]:
        paths.extend([plan.plan_path, plan.result_path])
    return {path: path.read_bytes() for path in paths}


def test_backup_scan_and_cleanup_reclaim_all_verified_copies(tmp_path):
    fixture = _backup_fixture(tmp_path)
    history_before = _backup_history_snapshot(fixture)
    preview = _scan(fixture)
    assert preview["failed"] is False
    assert preview["backups"]["cleanable_count"] == 2
    assert preview["backups"]["cleaned_count"] == 0
    assert all(path.is_dir() for path in fixture["backup_dirs"])
    assert not (fixture["program"] / "updates" / "tree-proofs").exists()
    summary = _clean(fixture)
    assert summary["failed"] is False
    assert summary["backups"]["cleanable_count"] == 2
    assert summary["backups"]["cleaned_count"] == 2
    assert not fixture["candidate_o"].exists()
    proof = (
        fixture["program"]
        / "updates"
        / "tree-proofs"
        / f"{fixture['package_a']['manifest'].package_sha256}.json"
    )
    assert proof.is_file()
    assert all(not path.exists() for path in fixture["backup_dirs"])
    assert _backup_history_snapshot(fixture) == history_before
    again = _scan(fixture)
    assert again["backups"]["cleanable_count"] == 0
    assert again["backups"]["cleaned_count"] == 0
    repeat = _clean(fixture)
    assert repeat["backups"]["cleaned_count"] == 0
    assert _backup_history_snapshot(fixture) == history_before


def test_single_verified_backup_is_cleaned(tmp_path):
    fixture = _backup_fixture(tmp_path, backups=1)
    preview = _scan(fixture)
    assert preview["backups"]["cleanable_count"] == 1
    summary = _clean(fixture)
    assert summary["backups"]["cleanable_count"] == 1
    assert summary["backups"]["cleaned_count"] == 1
    assert not fixture["backup_dirs"][0].exists()


def test_backup_same_time_tie_all_cleaned_and_no_proof_keeps_all(tmp_path):
    fixture = _backup_fixture(tmp_path, tie=True)
    summary = _clean(fixture)
    assert summary["backups"]["cleanable_count"] == 2
    assert summary["backups"]["cleaned_count"] == 2
    assert all(not path.exists() for path in fixture["backup_dirs"])

    fixture2 = _backup_fixture(tmp_path / "no-proof")
    fixture2["plan_o"].plan_path.unlink()
    fixture2["plan_o"].result_path.unlink()
    shutil.rmtree(fixture2["plan_o"].state_dir)
    shutil.rmtree(fixture2["candidate_o"], ignore_errors=True)
    shutil.rmtree(
        fixture2["program"] / "updates" / "tree-proofs", ignore_errors=True
    )
    preview2 = _scan(fixture2)
    assert preview2["backups"]["cleanable_count"] == 0
    summary2 = _clean(fixture2)
    assert summary2["backups"]["cleaned_count"] == 0
    assert all(path.is_dir() for path in fixture2["backup_dirs"])


def test_backup_extra_file_or_identity_mismatch_only_cleans_other_valid_copy(tmp_path):
    fixture = _backup_fixture(tmp_path / "extra")
    invalid = fixture["backup_dirs"][0]
    (invalid / "user-added.txt").write_text("keep", encoding="utf-8")
    preview = _scan(fixture)
    assert preview["backups"]["cleanable_count"] == 1
    summary = _clean(fixture)
    assert summary["backups"]["cleanable_count"] == 1
    assert summary["backups"]["cleaned_count"] == 1
    assert invalid.is_dir()
    assert (invalid / "user-added.txt").read_text(encoding="utf-8") == "keep"
    assert not fixture["backup_dirs"][1].exists()

    fixture2 = _backup_fixture(tmp_path / "identity")
    invalid2 = fixture2["backup_dirs"][0]
    identity_path = invalid2 / "_internal" / "build_identity.json"
    identity = json.loads(identity_path.read_text(encoding="utf-8"))
    identity["build_id"] = str(uuid.uuid4())
    identity_path.write_text(json.dumps(identity), encoding="utf-8")
    preview2 = _scan(fixture2)
    assert preview2["backups"]["cleanable_count"] == 1
    summary2 = _clean(fixture2)
    assert summary2["backups"]["cleanable_count"] == 1
    assert summary2["backups"]["cleaned_count"] == 1
    assert invalid2.is_dir()
    assert not fixture2["backup_dirs"][1].exists()


def test_busy_lock_and_live_helper_defer_all_cleanup(tmp_path):
    key, source = _key_and_source()
    package = _package(tmp_path, key=key, source=source, version="0.2.0")
    plan, candidate, data, credential = _make_plan(
        tmp_path,
        package=package,
        identity=_pre_identity(),
        download_id="a" * 24,
    )
    _write_success(plan, "2026-06-01T00:00:00Z")
    fixture = {
        "program": tmp_path / "program",
        "source": source,
        "data": data,
        "credential": credential,
    }
    lock = update_process.ExclusiveFileLock(
        tmp_path / "program" / ".update-install.lock"
    )
    lock.acquire()
    try:
        summary = _clean(fixture, now=datetime(2026, 6, 20, tzinfo=timezone.utc))
        assert summary["busy"] is True
        assert summary["cleaned_count"] == 0
        assert candidate.is_dir()
        assert (
            _scan(fixture, now=datetime(2026, 6, 20, tzinfo=timezone.utc))[
                "busy"
            ]
            is True
        )
    finally:
        lock.release()
    summary = _clean(fixture, now=datetime(2026, 6, 20, tzinfo=timezone.utc))
    assert summary["cleaned_count"] == 1
    assert not candidate.exists()


def test_backup_forged_proof_cannot_delete_extra_teacher_file(tmp_path):
    fixture = _backup_fixture(tmp_path)
    shutil.rmtree(fixture["candidate_o"])
    older = fixture["backup_dirs"][0]
    teacher = older / "teacher-notes.txt"
    teacher.write_text("keep me", encoding="utf-8")
    files, dirs = update_cleanup._walk_hashed_tree(older)
    proof = {
        "schema_version": 1,
        "package_sha256": fixture["package_a"]["manifest"].package_sha256,
        "package_size": fixture["package_a"]["manifest"].package_size,
        "tree_sha256": update_cleanup._tree_digest(files, dirs),
        "file_count": len(files),
        "dir_count": len(dirs),
        "total_bytes": sum(int(value[0]) for value in files.values()),
        "manifest": update_cleanup._manifest_proof_binding(
            fixture["package_a"]["manifest"]
        ),
    }
    proof_dir = fixture["program"] / "updates" / "tree-proofs"
    proof_dir.mkdir(parents=True, exist_ok=True)
    (proof_dir / f"{fixture['package_a']['manifest'].package_sha256}.json").write_text(
        json.dumps(proof), encoding="utf-8"
    )
    summary = _clean(fixture)
    assert summary["backups"]["cleaned_count"] == 0
    assert older.is_dir()
    assert teacher.read_text(encoding="utf-8") == "keep me"


@pytest.mark.parametrize("change", ["zip", "tree", "result"])
def test_staging_rechecked_after_proof_write(tmp_path, monkeypatch, change):
    key, source = _key_and_source()
    package = _package(tmp_path / "pkg", key=key, source=source, version="0.2.0")
    plan, candidate, data, credential = _make_plan(
        tmp_path, package=package, identity=_pre_identity(), download_id="a" * 24
    )
    _write_success(plan, "2026-06-01T00:00:00Z")
    fixture = {
        "program": tmp_path / "program",
        "source": source,
        "data": data,
        "credential": credential,
    }
    original = update_cleanup._write_tree_proof
    mutated = {"done": False}

    def patched(*args, **kwargs):
        result = original(*args, **kwargs)
        if result and not mutated["done"]:
            mutated["done"] = True
            if change == "zip":
                archive = candidate / "package.zip"
                stat = archive.stat()
                raw = bytearray(archive.read_bytes())
                raw[-1] ^= 0x01
                archive.write_bytes(bytes(raw))
                os.utime(archive, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            elif change == "tree":
                target = candidate / "KindergartenManager" / "KindergartenManager.exe"
                stat = target.stat()
                raw = bytearray(target.read_bytes())
                raw[0] ^= 0x01
                target.write_bytes(bytes(raw))
                os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            else:
                _write_result(
                    plan,
                    "unknown",
                    "INSTALL_PROCESS_EXITED",
                    "2026-06-20T00:00:00Z",
                )
        return result

    monkeypatch.setattr(update_cleanup, "_write_tree_proof", patched)
    summary = _clean(
        fixture, now=datetime(2026, 6, 20, 12, 0, tzinfo=timezone.utc)
    )
    assert mutated["done"] is True
    assert summary["cleaned_count"] == 0
    assert candidate.is_dir()
    assert (candidate / "package.zip").is_file()


def test_download_proof_never_overwrites_existing_file(tmp_path):
    key, source = _key_and_source()
    first = _package(tmp_path / "p1", key=key, source=source, version="0.2.0")
    second = _package(tmp_path / "p2", key=key, source=source, version="0.3.0")
    program = tmp_path / "program"
    program.mkdir()
    assert update_cleanup.save_verified_download_proof(
        program, "a" * 24, first["metadata"], source
    )
    proof_path = program / "updates" / "download-proofs" / f"{'a' * 24}.json"
    before = proof_path.read_bytes()
    assert not update_cleanup.save_verified_download_proof(
        program, "a" * 24, second["metadata"], source
    )
    assert proof_path.read_bytes() == before
    bad = program / "updates" / "download-proofs" / f"{'b' * 24}.json"
    bad.write_bytes(b"keep-existing-marker")
    assert not update_cleanup.save_verified_download_proof(
        program, "b" * 24, first["metadata"], source
    )
    assert bad.read_bytes() == b"keep-existing-marker"


def _manager_fixture(tmp_path):
    key, source = _key_and_source()
    package = _package(tmp_path / "pkg", key=key, source=source, version="0.2.0")
    plan, candidate, data, credential = _make_plan(
        tmp_path, package=package, identity=_pre_identity(), download_id="a" * 24
    )
    _write_success(plan, "2026-06-01T00:00:00Z")
    program = tmp_path / "program"
    manager = update_service.UpdateManager(
        _pre_identity(),
        source=source,
        staging_root=program / "updates" / "staging",
        data_dir=data,
        credential_root=credential,
        install_root=program,
    )
    return {
        "manager": manager,
        "program": program,
        "candidate": candidate,
        "plan": plan,
        "package": package,
        "source": source,
        "data": data,
        "credential": credential,
    }


def test_manager_and_host_storage_endpoints_are_safe_and_busy_aware(tmp_path):
    fixture = _manager_fixture(tmp_path)
    manager = fixture["manager"]
    candidate = fixture["candidate"]
    host = d1_host_api.D1HostApi(
        launch_token="T",
        verify_save_dir=tmp_path / "verify",
        update_manager=manager,
    )
    not_ready = host.get_update_storage_stats()
    assert not_ready["available"] is False
    assert not_ready["reason"] == "BRIDGE_NOT_READY"
    host._page_ready = True
    stats = host.get_update_storage_stats()
    assert stats["ok"] is True
    assert stats["summary"]["cleanable_count"] == 1
    assert candidate.is_dir()
    assert not (fixture["program"] / "updates" / "tree-proofs").exists()
    assert "a" * 24 not in json.dumps(stats)

    assert manager._storage_op_lock.acquire(blocking=False)
    try:
        busy = host.cleanup_update_storage()
        assert busy["busy"] is True
        assert busy["reason"] == "UPDATE_STORAGE_BUSY"
        assert candidate.is_dir()
    finally:
        manager._storage_op_lock.release()

    class Maint:
        def has_active_operation(self):
            return True

    host._maintenance_host = Maint()
    assert host.get_update_storage_stats()["busy"] is True
    assert candidate.is_dir()
    host._maintenance_host = None

    manager._state = "downloading"
    assert manager.storage_stats()["busy"] is True
    assert candidate.is_dir()
    manager._state = "idle"

    host._retired = True
    assert host.cleanup_update_storage()["available"] is False
    host._retired = False

    cleaned = host.cleanup_update_storage()
    assert cleaned["ok"] is True
    assert cleaned["summary"]["cleaned_count"] == 1
    assert not candidate.exists()
    assert "a" * 24 not in json.dumps(cleaned)


def test_manager_automatic_cleanup_proof_and_cancel_cleanup_safety(tmp_path):
    fixture = _manager_fixture(tmp_path)
    manager = fixture["manager"]
    candidate = fixture["candidate"]
    manager._start_old_cache_cleanup()
    for thread in list(manager._cache_cleanup_threads):
        thread.join(timeout=8)
    assert not candidate.exists()
    assert (
        fixture["program"]
        / "updates"
        / "tree-proofs"
        / f"{fixture['package']['manifest'].package_sha256}.json"
    ).is_file()

    # U1 post-verification download proof stays outside staging and doesn't
    # change the staging candidate contract.
    fixture2 = _manager_fixture(tmp_path / "proof")
    manager2 = fixture2["manager"]
    candidate2 = fixture2["candidate"]
    manager2._generation = 0
    manager2._state = "ready"
    manager2._staging_dir = candidate2
    manager2._download_id = "a" * 24
    manager2._metadata_raw = fixture2["package"]["metadata"]
    manager2._save_verified_download_proof(0, candidate2)
    proof = (
        fixture2["program"]
        / "updates"
        / "download-proofs"
        / f"{'a' * 24}.json"
    )
    assert proof.is_file()
    assert sorted(p.name for p in candidate2.iterdir()) == [
        "KindergartenManager",
        "package.zip",
    ]

    # Cancel cleanup only removes owned download temp files and keeps extra
    # teacher files / unowned directories intact.
    owned = fixture2["program"] / "updates" / "staging" / ("c" * 24)
    owned.mkdir(parents=True)
    (owned / "package.zip.part").write_bytes(b"part")
    (owned / "package.zip").write_bytes(b"zip")
    (owned / "package.zip.seg-000").write_bytes(b"seg")
    teacher = owned / "teacher-backup.db"
    teacher.write_bytes(b"precious")
    manager2._owned_staging_dirs.add(owned)
    manager2._download_id = "c" * 24
    manager2._staging_dir = owned
    manager2._state = "downloading"
    manager2._clean_cancel(owned)
    assert owned.is_dir()
    assert teacher.read_bytes() == b"precious"
    assert not (owned / "package.zip.part").exists()
    assert not (owned / "package.zip").exists()
    assert not (owned / "package.zip.seg-000").exists()

    unowned = fixture2["program"] / "updates" / "staging" / ("d" * 24)
    unowned.mkdir(parents=True)
    (unowned / "package.zip.part").write_bytes(b"keep")
    manager2._clean_cancel(unowned)
    assert (unowned / "package.zip.part").read_bytes() == b"keep"
