"""Verified extraction cleanup and conservative historical-cache regressions."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import update_cleanup
import update_install
import update_manifest
import update_process
from update_identity import AppIdentity
from update_manifest import canonical_json
from update_trust import ReleaseSource

CURRENT_VERSION = "0.1.0"
TARGET_VERSION = "0.2.0"
CURRENT_REV = "rev1"
TARGET_REV = "rev2"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _identity(channel: str = "stable") -> AppIdentity:
    return AppIdentity(
        app_id="kindergarten-manager-next",
        app_name="KindergartenManager",
        channel=channel,
        version=CURRENT_VERSION,
        build_id=str(uuid.uuid4()),
        package_format="pyinstaller-onedir-zip-v1",
        platform="windows",
        arch="x64",
        python="3.14.10",
        database_revision=CURRENT_REV,
    )


def _package_and_metadata(root: Path) -> tuple[bytes, bytes, ReleaseSource, update_manifest.UpdateManifest]:
    root.mkdir(parents=True, exist_ok=True)
    build_id = str(uuid.uuid4())
    package_root = "KindergartenManager"
    files = {
        "KindergartenManager.exe": b"MZ synthetic exe",
        "_internal/frontend/d1.html": b"<!doctype html><title>test</title>",
        "_internal/migrations_local/env.py": b"# synthetic migration\n",
        "_internal/app/assets/word_templates/daily_plan.docx": b"PK synthetic template",
        "_internal/build_identity.json": json.dumps(
            {
                "app_id": "kindergarten-manager-next",
                "app_name": "KindergartenManager",
                "channel": "stable",
                "version": TARGET_VERSION,
                "build_id": build_id,
                "package_format": "pyinstaller-onedir-zip-v1",
                "platform": "windows",
                "arch": "x64",
                "python": "3.14.10",
                "database_revision": TARGET_REV,
            }
        ).encode("utf-8"),
    }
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
            "version": TARGET_VERSION,
            "build_id": build_id,
            "package_format": "pyinstaller-onedir-zip-v1",
            "platform": "windows",
            "arch": "x64",
            "database_revision": TARGET_REV,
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
    key = Ed25519PrivateKey.generate()
    payload = {
        "app_id": "kindergarten-manager-next",
        "channel": "stable",
        "version": TARGET_VERSION,
        "build_id": build_id,
        "platform": "windows",
        "arch": "x64",
        "package_format": "pyinstaller-onedir-zip-v1",
        "package_root": package_root,
        "executable": "KindergartenManager.exe",
        "package_url": "/releases/package.zip",
        "package_size": len(raw),
        "package_sha256": _sha(raw),
        "database_revision": TARGET_REV,
        "supported_source_revisions": [CURRENT_REV],
        "release_notes": "synthetic",
        "published_at": "2026-11-15T00:00:00Z",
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
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    source = ReleaseSource(
        origin="https://updates.example.test",
        metadata_path="/stable/windows-x64/manifest.json",
        public_keys={"test-key": public},
        channel="stable",
    )
    manifest = update_manifest.parse_signed_manifest(
        metadata, source, CURRENT_VERSION, CURRENT_REV
    )
    return raw, metadata, source, manifest


def _fixture(
    root: Path,
    *,
    download_id: str = "a" * 24,
    staging_root: Path | None = None,
    tree: bool = True,
    result_status: str | None = "success",
    receipt_bad: bool = False,
):
    program = root / "program"
    install_staging = program / "updates" / "staging"
    staging = staging_root if staging_root is not None else install_staging
    candidate = staging / download_id
    candidate.mkdir(parents=True, exist_ok=True)
    package_bytes, metadata, source, manifest = _package_and_metadata(root / "source")
    package_zip = candidate / "package.zip"
    package_zip.write_bytes(package_bytes)
    if tree:
        update_manifest.verify_package_zip(package_zip, manifest, candidate)
    data = root / "data"
    credential = root / "credentials"
    data.mkdir(parents=True, exist_ok=True)
    credential.mkdir(parents=True, exist_ok=True)
    identity = _identity()
    plan = update_install.build_install_plan(
        identity=identity,
        manifest=manifest,
        metadata_raw=metadata,
        staging_dir=candidate,
        package_zip=package_zip,
        data_dir=data,
        credential_root=credential,
        install_root=program,
        app_dir=program / "app",
        test_only=True,
    )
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
        "pid": 4321,
        "creation_time": 134000000000000000,
    }
    if receipt_bad:
        receipt["nonce"] = "wrong"
    if result_status == "success":
        update_install.write_result(plan, "success", None, receipt=receipt)
    elif result_status is not None:
        code = (
            "INSTALL_READY_TIMEOUT"
            if result_status == "unknown"
            else "INSTALL_PACKAGE_INVALID"
        )
        update_install.write_result(plan, result_status, code)
    return SimpleNamespace(
        root=root,
        program=program,
        install_staging=install_staging,
        staging=staging,
        candidate=candidate,
        package_zip=package_zip,
        package_bytes=package_bytes,
        metadata=metadata,
        source=source,
        manifest=manifest,
        data=data,
        credential=credential,
        identity=identity,
        plan=plan,
        receipt=receipt,
        download_id=download_id,
    )


def _cleanup(fixture, **overrides):
    values = {
        "staging_root": fixture.install_staging,
        "install_root": fixture.program,
        "source": fixture.source,
        "data_dir": fixture.data,
        "credential_root": fixture.credential,
    }
    values.update(overrides)
    return update_cleanup.cleanup_old_downloads(**values)


def _patch_plan_and_receipt(fixture, **changes):
    raw = json.loads(fixture.plan.plan_path.read_text(encoding="utf-8"))
    raw.update(changes)
    fixture.plan.plan_path.write_text(json.dumps(raw), encoding="utf-8")
    if (fixture.candidate / "package.zip").exists() and fixture.receipt:
        result_raw = json.loads(
            fixture.plan.result_path.read_text(encoding="utf-8")
        )
        receipt = dict(result_raw.get("receipt") or {})
        for key in ("data_dir", "credential_root"):
            if key in changes:
                receipt[key] = changes[key]
        result_raw["receipt"] = receipt
        fixture.plan.result_path.write_text(
            json.dumps(result_raw), encoding="utf-8"
        )


def test_cleanup_removes_verified_historical_success_cache_only(tmp_path):
    fixture = _fixture(tmp_path / "ok")
    (fixture.data / "user.txt").write_text("keep", encoding="utf-8")
    (fixture.credential / "secret.txt").write_text("keep", encoding="utf-8")
    result = _cleanup(fixture)
    assert result["removed"] == [fixture.download_id]
    assert not fixture.candidate.exists()
    assert (fixture.data / "user.txt").read_text(encoding="utf-8") == "keep"
    assert (fixture.credential / "secret.txt").is_file()
    assert fixture.plan.plan_path.is_file()
    assert fixture.plan.result_path.is_file()


def test_cleanup_removes_no_tree_success_cache(tmp_path):
    fixture = _fixture(tmp_path / "no-tree", tree=False)
    result = _cleanup(fixture)
    assert result["removed"] == [fixture.download_id]
    assert not fixture.candidate.exists()


def test_cleanup_rejects_unrelated_staging_root(tmp_path):
    root = tmp_path / "wrong-root"
    program = root / "program"
    wrong_staging = root / "unrelated"
    fixture = _fixture(root, staging_root=wrong_staging)
    # Passing the unrelated directory as staging_root must be refused even
    # though its direct 24hex child is exactly what the success plan names.
    direct = _cleanup(fixture, staging_root=wrong_staging)
    assert direct["removed"] == []
    assert fixture.candidate.is_dir()
    assert fixture.package_zip.is_file()
    canonical = program / "updates" / "staging"
    canonical.mkdir(parents=True, exist_ok=True)
    result = _cleanup(fixture, staging_root=canonical)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()
    assert fixture.package_zip.is_file()


def test_cleanup_rejects_historical_data_root_inside_candidate(tmp_path):
    fixture = _fixture(tmp_path / "data-overlap")
    inside = fixture.candidate / "historical-data"
    _patch_plan_and_receipt(fixture, data_dir=str(inside))
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()
    assert fixture.package_zip.is_file()


@pytest.mark.parametrize("status", [None, "unknown", "failed"])
def test_cleanup_keeps_missing_unknown_or_failed_history(tmp_path, status):
    fixture = _fixture(tmp_path / status if status else tmp_path / "missing", result_status=status)
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()
    assert fixture.package_zip.is_file()


def test_cleanup_keeps_invalid_success_receipt_history(tmp_path):
    fixture = _fixture(tmp_path / "bad-receipt", receipt_bad=True)
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()


def test_cleanup_keeps_shared_reference(tmp_path):
    fixture = _fixture(tmp_path / "shared")
    second_root = tmp_path / "shared-second"
    second = update_install.build_install_plan(
        identity=fixture.identity,
        manifest=fixture.manifest,
        metadata_raw=fixture.metadata,
        staging_dir=fixture.candidate,
        package_zip=fixture.package_zip,
        data_dir=fixture.data,
        credential_root=fixture.credential,
        install_root=fixture.program,
        app_dir=fixture.program / "app",
        test_only=True,
    )
    receipt = dict(fixture.receipt)
    receipt["plan_id"] = second.plan_id
    receipt["nonce"] = second.nonce
    update_install.write_result(second, "success", None, receipt=receipt)
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()


def test_cleanup_keeps_extra_unknown_candidate_entry(tmp_path):
    fixture = _fixture(tmp_path / "extra-candidate")
    extra = fixture.candidate / "user-notes.txt"
    extra.write_text("do not delete", encoding="utf-8")
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()
    assert extra.read_text(encoding="utf-8") == "do not delete"
    assert fixture.package_zip.is_file()


def test_cleanup_keeps_extra_unknown_tree_file(tmp_path):
    fixture = _fixture(tmp_path / "extra-tree")
    extra = fixture.candidate / "KindergartenManager" / "_internal" / "user.txt"
    extra.write_text("do not delete", encoding="utf-8")
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert extra.read_text(encoding="utf-8") == "do not delete"
    assert fixture.package_zip.is_file()


def test_cleanup_keeps_zip_with_same_size_mtime_but_changed_hash(tmp_path):
    fixture = _fixture(tmp_path / "tampered-zip")
    original = fixture.package_zip.read_bytes()
    stat = fixture.package_zip.stat()
    changed = bytearray(original)
    changed[-1] ^= 0x01
    fixture.package_zip.write_bytes(bytes(changed))
    os.utime(
        fixture.package_zip,
        ns=(stat.st_atime_ns, stat.st_mtime_ns),
    )
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.package_zip.is_file()


def test_cleanup_keeps_live_helper_and_busy_lock(tmp_path):
    live = _fixture(tmp_path / "live-helper")
    update_install.write_helper_process(live.plan)
    assert _cleanup(live)["removed"] == []
    assert live.candidate.is_dir()

    locked = _fixture(tmp_path / "busy-lock")
    lock = update_process.ExclusiveFileLock(locked.program / ".update-install.lock")
    lock.acquire()
    try:
        assert _cleanup(locked)["removed"] == []
        assert locked.candidate.is_dir()
    finally:
        lock.release()


def test_cleanup_keeps_linked_state_file(tmp_path):
    fixture = _fixture(tmp_path / "linked-state")
    metadata = Path(fixture.plan.metadata_path)
    link_copy = tmp_path / "linked-state" / "metadata-hardlink.json"
    try:
        os.link(metadata, link_copy)
    except OSError:
        pytest.skip("synthetic hardlinks are not available here")
    original = metadata.read_bytes()
    assert link_copy.read_bytes() == original
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()
    assert metadata.read_bytes() == original
    assert link_copy.read_bytes() == original


def test_cleanup_keeps_tampered_signed_metadata(tmp_path):
    fixture = _fixture(tmp_path / "bad-metadata")
    metadata = Path(fixture.plan.metadata_path)
    raw = json.loads(metadata.read_text(encoding="utf-8"))
    envelope = json.loads(raw["raw"])
    envelope["payload"]["release_notes"] = "tampered"
    raw["raw"] = json.dumps(envelope, ensure_ascii=False)
    metadata.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    result = _cleanup(fixture)
    assert result["removed"] == []
    assert fixture.candidate.is_dir()


def test_cleanup_verified_extraction_deletes_only_exact_verified_files(tmp_path):
    staging = tmp_path / "u1-staging"
    staging.mkdir()
    package_bytes, _metadata, _source, manifest = _package_and_metadata(
        tmp_path / "source"
    )
    package_zip = staging / "package.zip"
    package_zip.write_bytes(package_bytes)
    verified = update_manifest.verify_package_zip(package_zip, manifest, staging)
    extra = verified.root / "_internal" / "user-added.txt"
    extra.write_text("keep", encoding="utf-8")
    assert (
        update_cleanup.cleanup_verified_extraction(
            verified.root, staging, verified.files
        )
        is False
    )
    assert verified.root.is_dir()
    assert extra.read_text(encoding="utf-8") == "keep"
    extra.unlink()
    assert (
        update_cleanup.cleanup_verified_extraction(
            verified.root, staging, verified.files
        )
        is True
    )
    assert not verified.root.exists()
    assert package_zip.read_bytes() == package_bytes
