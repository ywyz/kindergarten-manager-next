"""WD3 G2-02 protected device ledger v1->v2 and expanded fact tests."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

import backup_chain as bc
import continuity_store as cs
from app.local import credentials

F = "f" * 32
D = "d" * 32
T = "t" * 32
C = "c" * 32
TARGET = cs.target_key("webdav", "https://dav.example/backup/", "teacher")
NAME = "kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup"


def _canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _checksum(state):
    return hashlib.sha256(
        _canonical({k: v for k, v in state.items() if k != "checksum"})
    ).hexdigest()


def _v1_state(*, operations=None, scopes=None):
    seed = "1" * 32
    now = "2026-12-31T12:00:00.000000Z"
    state = {
        "version": 1,
        "device_id": D,
        "generation": seed,
        "profile_id": F,
        "observed_n": 7,
        "created_at": now,
        "updated_at": now,
        "scopes": scopes if scopes is not None else {},
        "operations": operations if operations is not None else {},
        "restore": None,
        "last_restore_completed": None,
        "configs": {},
        "config_transitions": {},
        "last_local_success": None,
        "plan_success": None,
        "last_failure": None,
        "checksum": "",
    }
    state["checksum"] = _checksum(state)
    return state


def _write_raw_ledger(store: cs.ContinuityStore, raw: bytes) -> None:
    bc.write_private_json(
        store.path, store.store_dir, store.credential_root, raw
    )


def _op(
    op_id,
    *,
    stage,
    n=7,
    scope_key=None,
    snapshot=None,
    sha=None,
    size=10,
    upload_started_at=None,
):
    snapshot = snapshot or hashlib.sha256(op_id.encode()).hexdigest()[:32]
    sha = sha or hashlib.sha256(op_id.encode()).hexdigest()
    name = f"kgm-backup-20261231T120000Z-{snapshot}.kgmbackup"
    now = "2026-12-31T12:00:00.000000Z"
    record = {
        "operation_id": op_id,
        "request_id": f"req-{op_id}",
        "kind": "backup",
        "category": "webdav",
        "trigger": "manual",
        "scope_key": scope_key
        or cs._scope_key(D, "1" * 32, F, "webdav", TARGET, C),
        "device_id": D,
        "generation": "1" * 32,
        "profile_id": F,
        "target": TARGET,
        "config_generation": C,
        "plan_revision": None,
        "policy_generation": None,
        "stage": stage,
        "created_at": now,
        "updated_at": now,
        "snapshot_id": snapshot,
        "n": n,
        "package_sha256": sha,
        "package_size": size,
        "target_name": name,
        "manifest_created_at": "2026-12-31T12:00:00+00:00",
        "confirmed_at": now if stage == "confirmed" else None,
        "last_error": None,
        "proof_kind": "sha256" if stage == "confirmed" else None,
        "remote_sha256": sha if stage == "confirmed" else None,
        "remote_size": size if stage == "confirmed" else None,
    }
    if upload_started_at is not None:
        record["upload_started_at"] = upload_started_at
    return record


def _v1_scope():
    return {
        "scope_key": cs._scope_key(D, "1" * 32, F, "webdav", TARGET, C),
        "device_id": D,
        "generation": "1" * 32,
        "profile_id": F,
        "target_kind": "webdav",
        "target": TARGET,
        "config_generation": C,
        "coverage": {
            "k": 7,
            "snapshot_id": "b" * 32,
            "package_sha256": "b" * 64,
            "package_size": 11,
            "confirmed_at": "2026-12-31T12:00:00.000000Z",
            "established_by": "upload",
            "adopted_at": None,
        },
        "last_confirmed_upload": {
            "at": "2026-12-31T12:00:00.000000Z",
            "n": 7,
            "snapshot_id": "b" * 32,
            "package_sha256": "b" * 64,
            "package_size": 11,
            "target_name": "kgm-backup-20261231T120000Z-" + "b" * 32 + ".kgmbackup",
        },
        "last_adoption": None,
        "last_failure": None,
        "created_at": "2026-12-31T12:00:00.000000Z",
        "updated_at": "2026-12-31T12:00:00.000000Z",
    }


def test_v1_migration_restricted_backup_validates_and_reopens(tmp_path):
    cred = tmp_path / "cred"
    bootstrap = cs.ContinuityStore(cred)
    bootstrap.load()
    v1 = _v1_state(
        scopes={cs._scope_key(D, "1" * 32, F, "webdav", TARGET, C): _v1_scope()},
        operations={
            "old-uploading": _op("old-uploading", stage="uploading", n=6),
            "old-pending": _op("old-pending", stage="pending_result", n=7),
            "old-confirmed": _op("old-confirmed", stage="confirmed", n=5),
        },
    )
    raw = _canonical(v1)
    _write_raw_ledger(bootstrap, raw)

    store = cs.ContinuityStore(cred)
    state = store.load()
    assert state["version"] == 2
    assert state["device_id"] == D
    assert state["generation"] == "1" * 32
    assert state["profile_id"] == F
    assert state["observed_n"] == 7
    scope = next(iter(state["scopes"].values()))
    assert scope["coverage"]["k"] == 7
    assert state["operations"]["old-uploading"]["stage"] == "uploading"
    assert state["operations"]["old-pending"]["stage"] == "pending_result"
    assert state["operations"]["old-confirmed"]["stage"] == "confirmed"
    for op_id in ("old-uploading", "old-pending", "old-confirmed"):
        assert state["operations"][op_id]["possibly_sent"] is True
    assert state["operations"]["old-confirmed"]["package_verified"] is True
    assert state["operations"]["old-uploading"]["package_verified"] is False
    assert state["operations"]["old-confirmed"]["descriptor_state"] == "legacy"
    assert store.backup_v1_path.is_file()
    assert store.backup_v1_path.read_bytes() == raw
    # Reopen reads v2 directly and does not overwrite the preserved backup.
    reopened = cs.ContinuityStore(cred).load()
    assert reopened["version"] == 2
    assert store.backup_v1_path.read_bytes() == raw


def test_v1_migration_conflict_and_bad_history_fail_closed(tmp_path):
    cred = tmp_path / "cred"
    bootstrap = cs.ContinuityStore(cred)
    bootstrap.load()
    v1 = _v1_state(operations={"pending": _op("pending", stage="pending_result")})
    raw = _canonical(v1)
    _write_raw_ledger(bootstrap, raw)
    bc.write_private_json(
        bootstrap.backup_v1_path,
        bootstrap.store_dir,
        bootstrap.credential_root,
        b'{"version":1,"conflict":true}',
    )
    with pytest.raises(cs.ContinuityStoreError) as caught:
        cs.ContinuityStore(cred).load()
    assert caught.value.code == "CONTINUITY_LEDGER_MIGRATION_CONFLICT"
    assert bootstrap.path.read_bytes() == raw

    # Corrupt v1 checksum: refuse without creating a backup or rewriting main.
    bootstrap.backup_v1_path.unlink()
    bad = json.loads(raw)
    bad["observed_n"] = 999
    _write_raw_ledger(bootstrap, _canonical(bad))
    with pytest.raises(cs.ContinuityStoreError) as caught:
        cs.ContinuityStore(cred).load()
    assert caught.value.code == "CONTINUITY_LEDGER_CORRUPT"
    assert not bootstrap.backup_v1_path.exists()
    assert bootstrap.path.read_bytes() == _canonical(bad)

    # Interrupted after backup creation but before swap: matching backup resumes.
    _write_raw_ledger(bootstrap, raw)
    bc.write_private_json(
        bootstrap.backup_v1_path,
        bootstrap.store_dir,
        bootstrap.credential_root,
        raw,
    )
    migrated = cs.ContinuityStore(cred).load()
    assert migrated["version"] == 2
    assert bootstrap.backup_v1_path.read_bytes() == raw

    # Corrupt preserved historical backup disables the ledger on v2 load.
    bc.write_private_json(
        bootstrap.backup_v1_path,
        bootstrap.store_dir,
        bootstrap.credential_root,
        b"not-a-valid-v1-ledger",
    )
    with pytest.raises(cs.ContinuityStoreError) as caught:
        cs.ContinuityStore(cred).load()
    assert caught.value.code == "CONTINUITY_LEDGER_HISTORY_INVALID"


def test_v1_possibly_sent_retire_and_supersede_are_preserved(tmp_path):
    cred = tmp_path / "cred"
    store = cs.ContinuityStore(cred)
    store.load()
    scope_key = cs._scope_key(D, "1" * 32, F, "webdav", TARGET, C)
    v1 = _v1_state(
        scopes={scope_key: _v1_scope()},
        operations={
            "uploading": _op(
                "uploading", stage="uploading", n=6, scope_key=scope_key
            ),
            "pending": _op(
                "pending", stage="pending_result", n=8, scope_key=scope_key
            ),
        },
    )
    _write_raw_ledger(store, _canonical(v1))
    migrated = cs.ContinuityStore(cred)
    state = migrated.load()
    assert state["operations"]["uploading"]["possibly_sent"] is True
    assert state["operations"]["pending"]["possibly_sent"] is True

    migrated.retire_operations(["uploading"], code="HOST_RETIRED")
    state = migrated.load()
    assert state["operations"]["uploading"]["stage"] == "stale"
    assert state["operations"]["uploading"]["possibly_sent"] is True
    assert state["operations"]["uploading"]["transport_accepted"] is True

    new_sha = "e" * 64
    new_snapshot = "e" * 32
    new_name = f"kgm-backup-20261231T120000Z-{new_snapshot}.kgmbackup"
    migrated.begin_operation(
        "newer",
        kind="backup",
        category="webdav",
        target=TARGET,
        config_generation=C,
        trigger="manual",
    )
    migrated.freeze_operation(
        "newer",
        snapshot_id=new_snapshot,
        n=8,
        package_sha256=new_sha,
        package_size=10,
        target_name=new_name,
        lineage_id=F,
    )
    migrated.mark_uploading(
        "newer",
        package_sha256=new_sha,
        package_size=10,
        target_name=new_name,
    )
    confirmed = migrated.record_upload_proof(
        "newer",
        remote_name=new_name,
        remote_size=10,
        remote_sha256=new_sha,
    )
    assert confirmed["state"] == "confirmed"
    state = migrated.load()
    old_pending = state["operations"]["pending"]
    assert old_pending["stage"] == "superseded"
    assert old_pending["possibly_sent"] is True
    assert old_pending["superseded_by"] == "newer"


def test_ledger_2mib_read_write_and_credentials_default_1mib_cap(tmp_path):
    assert credentials.MAX_BLOB_LEN == 1 << 20
    cred = tmp_path / "cred"
    store = cs.ContinuityStore(cred)
    store.load()
    blob_path = store.store_dir / "cap-probe.bin"
    data = b"x" * (1536 * 1024)
    bc.write_private_json(
        blob_path, store.store_dir, store.credential_root, data
    )
    owner_sid = credentials._validate_raw_aliases(blob_path)
    root_handle = credentials._open_managed_dir(store.credential_root, owner_sid)
    try:
        dir_handle = credentials._open_managed_dir(store.store_dir, owner_sid)
        try:
            handle = credentials._open_verified_file(
                blob_path, owner_sid, "probe"
            )
            try:
                with pytest.raises(credentials.LocalStorageError):
                    credentials._read_file_bounded(handle, "probe")
                got = credentials._read_file_bounded(
                    handle, "probe", max_bytes=2 * 1024 * 1024
                )
                assert got == data
            finally:
                credentials._kernel32.CloseHandle(handle)
        finally:
            credentials._kernel32.CloseHandle(dir_handle)
    finally:
        credentials._kernel32.CloseHandle(root_handle)
    blob_path.unlink()

    # Build a valid v2 ledger above 1 MiB with <=128 scopes; load and mutate it.
    base_state = store.load()
    scopes = {}
    template = base_state["scopes"]
    scope = _v1_scope()
    now = "2026-12-31T12:00:00.000000Z"
    scope.update(
        {
            "verified_packages": {},
            "relation": None,
            "inherited_point": None,
            "base": None,
            "branches": [],
            "choice": None,
            "seen_branches": [],
            "target_consent": None,
            "device_alias": None,
        }
    )
    for scope_index in range(72):
        key = hashlib.sha256(f"scope-{scope_index}".encode()).hexdigest()
        item = json.loads(json.dumps(scope))
        item["scope_key"] = key
        item["target"] = key
        item["config_generation"] = hashlib.sha256(
            f"cfg-{scope_index}".encode()
        ).hexdigest()
        packages = {}
        for pkg_index in range(45):
            sid = hashlib.sha256(
                f"pkg-{scope_index}-{pkg_index}".encode()
            ).hexdigest()[:32]
            sha = hashlib.sha256(
                f"sha-{scope_index}-{pkg_index}".encode()
            ).hexdigest()
            packages[sid] = {
                "snapshot_id": sid,
                "package_sha256": sha,
                "package_size": 123456,
                "family_id": F,
                "change_seq": 7,
                "created_at": now,
                "source_state": "unknown",
                "parent_snapshot_id": None,
                "parent_package_sha256": None,
                "verified_at": now,
            }
        item["verified_packages"] = packages
        scopes[key] = item
    large = dict(base_state)
    large["scopes"] = scopes
    large.pop("checksum", None)
    large["checksum"] = _checksum(large)
    raw = _canonical(large)
    assert 1024 * 1024 < len(raw) <= cs.MAX_LEDGER_BYTES
    _write_raw_ledger(store, raw)
    loaded = cs.ContinuityStore(cred).load()
    assert len(loaded["scopes"]) == 72
    cs.ContinuityStore(cred).record_target_consent(
        "webdav", TARGET, C
    )
    reloaded = cs.ContinuityStore(cred).load()
    assert len(reloaded["scopes"]) == 73
    assert reloaded["version"] == 2
    assert cs.ContinuityStore(cred).scope_facts(
        "webdav", TARGET, C
    )["target_consent"]["consented"] is True
    assert store.path.stat().st_size > 1024 * 1024


def test_v2_operation_source_consent_alias_descriptor_and_relation_facts(tmp_path):
    store = cs.ContinuityStore(tmp_path / "cred")
    store.sync_archive(F, observed_n=5)
    store.mark_config_pending(
        "webdav", old_generation=None, new_generation=C, target=TARGET
    )
    store.complete_config_transition(
        "webdav", new_generation=C, target=TARGET
    )
    consent = store.record_target_consent("webdav", TARGET, C, consent_version=1)
    alias = consent["alias"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{16,64}", alias)
    again = store.record_target_consent("webdav", TARGET, C, consent_version=1)
    assert again["alias"] == alias
    facts = store.scope_facts("webdav", TARGET, C)
    assert facts["target_consent"]["consented"] is True
    assert facts["device_alias"]["alias"] == alias

    parent_sid = "b" * 32
    parent_sha = "b" * 64
    store.begin_operation(
        "op-v2",
        kind="backup",
        category="webdav",
        target=TARGET,
        config_generation=C,
        trigger="scheduled",
        plan_revision=17,
        policy_generation="policy-1",
        host_id="host-1",
        check_id="check-1",
        source={"state": "parent", "parent_snapshot_id": parent_sid,
                "parent_package_sha256": parent_sha},
    )
    op_before = store.load()["operations"]["op-v2"]
    assert op_before["host_id"] == "host-1"
    assert op_before["check_id"] == "check-1"
    assert op_before["plan_revision"] == 17
    assert op_before["trigger"] == "scheduled"
    assert op_before["policy_generation"] == "policy-1"
    assert op_before["source"]["state"] == "parent"

    sha = "a" * 64
    snapshot = "a" * 32
    name = f"kgm-backup-20261231T120000Z-{snapshot}.kgmbackup"
    store.freeze_operation(
        "op-v2",
        snapshot_id=snapshot,
        n=6,
        package_sha256=sha,
        package_size=10,
        target_name=name,
        manifest_created_at="2026-12-31T12:00:00+00:00",
        lineage_id=F,
        snapshot_source={
            "state": "parent",
            "parent_snapshot_id": parent_sid,
            "parent_package_sha256": parent_sha,
        },
    )
    store.mark_uploading(
        "op-v2", package_sha256=sha, package_size=10, target_name=name
    )
    store.record_upload_accepted(
        "op-v2", remote_name=name, status=201
    )
    accepted = store.operation_detail("op-v2")
    assert accepted["transport_accepted"] is True
    assert accepted["possibly_sent"] is True
    assert accepted["package_verified"] is False
    assert accepted["n"] == 6
    assert accepted["source"]["state"] == "parent"
    assert accepted["source"]["parent_snapshot_id"] == parent_sid
    assert accepted["source"]["family_id"] == F
    assert accepted["source"]["change_seq"] == 6
    assert accepted["frozen"]["target_name"] == name

    proof = store.record_package_proof(
        "op-v2",
        remote_name=name,
        remote_size=10,
        remote_sha256=sha,
        descriptor_required=True,
    )
    assert proof["state"] == "confirmed"
    assert proof["updated_k"] is True
    detail = store.operation_detail("op-v2")
    assert detail["package_verified"] is True
    assert detail["descriptor_state"] == "pending"
    assert detail["descriptor_required"] is True
    assert detail["settled_at"]
    # A newer success must not drop the older descriptor-pending operation.
    sibling = "c" * 32
    sibling_sha = "c" * 64
    sibling_name = f"kgm-backup-20261231T120000Z-{sibling}.kgmbackup"
    store.begin_operation(
        "op-newer",
        kind="backup",
        category="webdav",
        target=TARGET,
        config_generation=C,
        trigger="manual",
    )
    store.freeze_operation(
        "op-newer",
        snapshot_id=sibling,
        n=7,
        package_sha256=sibling_sha,
        package_size=10,
        target_name=sibling_name,
        lineage_id=F,
        snapshot_source={"state": "parent", "parent_snapshot_id": snapshot,
                         "parent_package_sha256": sha},
    )
    store.mark_uploading(
        "op-newer",
        package_sha256=sibling_sha,
        package_size=10,
        target_name=sibling_name,
    )
    store.record_upload_proof(
        "op-newer",
        remote_name=sibling_name,
        remote_size=10,
        remote_sha256=sibling_sha,
    )
    older = store.operation_detail("op-v2")
    assert older["descriptor_state"] == "pending"
    assert older["package_verified"] is True
    assert store.scope_facts("webdav", TARGET, C)["coverage"]["k"] == 7

    store.record_descriptor_complete(
        "op-v2",
        descriptor_name=name + ".continuity.json",
        descriptor_sha256="d" * 64,
    )
    detail = store.operation_detail("op-v2")
    assert detail["descriptor_state"] == "complete"
    assert detail["descriptor_name"] == name + ".continuity.json"
    assert detail["relation_state"] == "pending"

    # Separate scope facts: verified package, relation/branches/seen, base,
    # inherited point, teacher choice invalidation.
    store.record_verified_package(
        "webdav", TARGET, C,
        snapshot_id=snapshot, package_sha256=sha, package_size=10,
        family_id=F, change_seq=6, created_at="2026-12-31T12:00:00+00:00",
        source_state="parent", parent_snapshot_id=parent_sid,
        parent_package_sha256=parent_sha,
    )
    store.record_base(
        "webdav", TARGET, C,
        snapshot_id=snapshot, package_sha256=sha, change_seq=6,
    )
    store.record_inherited_point(
        "webdav", TARGET, C,
        snapshot_id=sibling, package_sha256=sibling_sha, change_seq=7,
    )
    store.record_relation_result(
        "webdav", TARGET, C,
        {
            "classification": "diverged",
            "reason": "MULTIPLE_BRANCHES",
            "effective_base_snapshot_id": snapshot,
            "branches": [snapshot, sibling],
            "seen_branches": [snapshot, sibling],
            "blockers": [],
            "unsaved_input": False,
        },
    )
    store.record_teacher_choice(
        "webdav", TARGET, C,
        choice="keep_both",
        viewed_branches=[snapshot, sibling],
        selected_snapshot_id=None,
    )
    facts = store.scope_facts("webdav", TARGET, C)
    assert facts["verified_packages"][snapshot]["package_sha256"] == sha
    assert facts["base"]["snapshot_id"] == snapshot
    assert facts["inherited_point"]["snapshot_id"] == sibling
    assert facts["coverage"]["k"] == 7
    assert facts["relation"]["classification"] == "diverged"
    assert set(facts["branches"]) == {snapshot, sibling}
    assert set(facts["seen_branches"]) >= {snapshot, sibling}
    assert facts["choice"]["choice"] == "keep_both"
    # A new branch invalidates the old choice, never silently keeps it.
    newer = "9" * 32
    store.record_branch_seen("webdav", TARGET, C, newer)
    facts = store.scope_facts("webdav", TARGET, C)
    assert newer in facts["seen_branches"]
    assert facts["choice"]["invalidated"] is True
    with pytest.raises(cs.ContinuityStoreError) as caught:
        store.record_teacher_choice(
            "webdav", TARGET, C,
            choice="adopt_remote",
            viewed_branches=[snapshot],
            selected_snapshot_id=sibling,
        )
    assert caught.value.code == "CONTINUITY_CHOICE_STALE"

    # Config generation switch and restore-like new scope do not carry consent/alias.
    new_c = "z" * 32
    store.mark_config_pending(
        "webdav", old_generation=C, new_generation=new_c, target=TARGET
    )
    store.complete_config_transition(
        "webdav", new_generation=new_c, target=TARGET
    )
    new_facts = store.scope_facts("webdav", TARGET, new_c)
    assert new_facts["target_consent"] is None
    assert new_facts["device_alias"] is None
    assert new_facts["base"] is None
    assert new_facts["seen_branches"] == []


def test_descriptor_failure_keeps_package_and_relation_pending(tmp_path):
    store = cs.ContinuityStore(tmp_path / "cred")
    store.sync_archive(F, observed_n=5)
    target = cs.target_key("webdav", "https://dav.example/backup/", "teacher")
    config = "q" * 32
    store.mark_config_pending("webdav", old_generation=None, new_generation=config, target=target)
    store.complete_config_transition("webdav", new_generation=config, target=target)
    sha = "f" * 64
    snapshot = "f" * 32
    name = f"kgm-backup-20261231T120000Z-{snapshot}.kgmbackup"
    store.begin_operation(
        "op-fail", kind="backup", category="webdav", target=target,
        config_generation=config, trigger="manual",
    )
    store.freeze_operation(
        "op-fail", snapshot_id=snapshot, n=6, package_sha256=sha,
        package_size=10, target_name=name, lineage_id=F,
    )
    store.mark_uploading("op-fail", package_sha256=sha, package_size=10, target_name=name)
    store.record_package_proof(
        "op-fail", remote_name=name, remote_size=10, remote_sha256=sha,
        descriptor_required=True,
    )
    before = store.scope_facts("webdav", target, config)["coverage"]
    store.record_descriptor_failed("op-fail", reason_code="WEBDAV_DESCRIPTOR_COLLISION")
    detail = store.operation_detail("op-fail")
    assert detail["package_verified"] is True
    assert detail["descriptor_state"] == "failed"
    assert detail["descriptor_error"] == "WEBDAV_DESCRIPTOR_COLLISION"
    assert detail["relation_state"] == "pending"
    after = store.scope_facts("webdav", target, config)["coverage"]
    assert after["k"] == before["k"] == 6
    assert store.operation_detail("op-fail")["descriptor_state"] == "failed"


def test_restore_isolates_new_scope_facts_from_old_consent_and_alias(tmp_path):
    store = cs.ContinuityStore(tmp_path / "cred")
    store.sync_archive(F, observed_n=5)
    target = cs.target_key("webdav", "https://dav.example/backup/", "teacher")
    config = "r" * 32
    store.mark_config_pending(
        "webdav", old_generation=None, new_generation=config, target=target
    )
    store.complete_config_transition(
        "webdav", new_generation=config, target=target
    )
    old_consent = store.record_target_consent("webdav", target, config)
    old_alias = old_consent["alias"]
    store.record_branch_seen("webdav", target, config, "a" * 32)
    snapshot = "b" * 32
    sha = "b" * 64
    op_id = "o" * 32
    name = f"kgm-backup-20261231T120000Z-{snapshot}.kgmbackup"
    continuity = {
        "state": "archive",
        "has_profile": True,
        "profile_id": F,
        "lineage_id": F,
        "change_seq": 6,
    }
    transition = {
        "operation_id": op_id,
        "snapshot_id": snapshot,
        "package_sha256": sha,
        "package_bytes": 10,
        "source_revision": "20270101_0032_snapshot_lineage",
        "target_revision": "20270101_0032_snapshot_lineage",
        "source_continuity": continuity,
        "old_continuity": continuity,
        "target_continuity": continuity,
        "source_identity": {"target_name": name},
    }
    store.set_restore_context(
        op_id,
        {
            "kind": "webdav",
            "target": target,
            "config_generation": config,
            "trusted": True,
            "package_sha256": sha,
            "package_size": 10,
            "snapshot_id": snapshot,
            "target_name": name,
        },
    )
    store.restore_pending(transition)
    store.restore_committed(transition)
    state = store.load()
    assert state["restore"] is None
    assert state["generation"] != "1" * 32
    new_facts = store.scope_facts("webdav", target, config)
    assert new_facts["target_consent"] is None
    assert new_facts["device_alias"] is None
    assert new_facts["seen_branches"] == []
    assert new_facts["choice"] is None
    assert new_facts["relation"] is None
    assert new_facts["base"]["snapshot_id"] == snapshot
    assert new_facts["inherited_point"]["snapshot_id"] == snapshot
    # The old generation scope remains isolated with its own consent/alias.
    old_scopes = [
        scope
        for key, scope in state["scopes"].items()
        if key != new_facts["scope_key"]
    ]
    assert any(
        isinstance(scope.get("device_alias"), dict)
        and scope["device_alias"].get("alias") == old_alias
        for scope in old_scopes
    )


def test_strict_version_type_and_duplicate_keys_reject_without_rewrite(tmp_path):
    cred = tmp_path / "cred"
    store = cs.ContinuityStore(cred)
    store.sync_archive(F, observed_n=5)
    # Valid v2 baseline raw.
    valid_v2 = store.path.read_bytes()

    for bad_version in (True, 1.0, "2", 3):
        raw = json.loads(valid_v2)
        raw["version"] = bad_version
        raw["checksum"] = _checksum(raw)
        payload = _canonical(raw)
        _write_raw_ledger(store, payload)
        with pytest.raises(cs.ContinuityStoreError) as caught:
            cs.ContinuityStore(cred).load()
        assert caught.value.code == "CONTINUITY_LEDGER_CORRUPT"
        assert store.path.read_bytes() == payload
        assert not store.backup_v1_path.exists()

    # v1 with bool/float version must not be interpreted as 1 and migrated.
    for bad_version in (True, 1.0):
        v1 = _v1_state(operations={"op": _op("op", stage="pending_result")})
        v1["version"] = bad_version
        v1["checksum"] = _checksum(v1)
        payload = _canonical(v1)
        _write_raw_ledger(store, payload)
        with pytest.raises(cs.ContinuityStoreError) as caught:
            cs.ContinuityStore(cred).load()
        assert caught.value.code == "CONTINUITY_LEDGER_CORRUPT"
        assert store.path.read_bytes() == payload
        assert not store.backup_v1_path.exists()

    # Duplicate keys anywhere are corrupt and never rewritten/migrated.
    now = "2026-12-31T12:00:00.000000Z"
    duplicate_raw = (
        b'{"version":2,"version":2,"device_id":"' + D.encode() + b'",'
        b'"generation":"' + ("1" * 32).encode() + b'","scopes":{},"operations":{},'
        b'"configs":{},"config_transitions":{},"checksum":"deadbeef"}'
    )
    _write_raw_ledger(store, duplicate_raw)
    with pytest.raises(cs.ContinuityStoreError) as caught:
        cs.ContinuityStore(cred).load()
    assert caught.value.code == "CONTINUITY_LEDGER_CORRUPT"
    assert store.path.read_bytes() == duplicate_raw
    assert not store.backup_v1_path.exists()

    nested = (
        b'{"version":2,"device_id":"' + D.encode() + b'",'
        b'"generation":"' + ("1" * 32).encode() + b'",'
        b'"scopes":{"k":{"x":1,"x":2}},"operations":{},'
        b'"configs":{},"config_transitions":{},"checksum":"deadbeef"}'
    )
    _write_raw_ledger(store, nested)
    with pytest.raises(cs.ContinuityStoreError) as caught:
        cs.ContinuityStore(cred).load()
    assert caught.value.code == "CONTINUITY_LEDGER_CORRUPT"
    assert store.path.read_bytes() == nested
    assert not store.backup_v1_path.exists()
    assert now


def test_v1_possibly_sent_terminals_survive_prune_and_scope_retained(tmp_path):
    cred = tmp_path / "cred"
    store = cs.ContinuityStore(cred)
    store.load()
    scope_key = cs._scope_key(D, "1" * 32, F, "webdav", TARGET, C)
    started = "2026-12-31T11:00:00.000000Z"
    v1 = _v1_state(
        scopes={scope_key: _v1_scope()},
        operations={
            "confirmed": _op(
                "confirmed", stage="confirmed", n=5, scope_key=scope_key,
                upload_started_at=started,
            ),
            "uploading": _op(
                "uploading", stage="uploading", n=6, scope_key=scope_key,
                upload_started_at=started,
            ),
            "pending_low": _op(
                "pending_low", stage="pending_result", n=7, scope_key=scope_key,
                upload_started_at=started,
            ),
            "pending_high": _op(
                "pending_high", stage="pending_result", n=20, scope_key=scope_key,
                upload_started_at=started,
            ),
            "failed_sent": _op(
                "failed_sent", stage="failed", n=6, scope_key=scope_key,
                upload_started_at=started,
            ),
            "canceled_sent": _op(
                "canceled_sent", stage="canceled", n=6, scope_key=scope_key,
                upload_started_at=started,
            ),
            "failed_unsent": _op(
                "failed_unsent", stage="failed", n=6, scope_key=scope_key
            ),
            "canceled_unsent": _op(
                "canceled_unsent", stage="canceled", n=6, scope_key=scope_key
            ),
            "stale_unsent": _op(
                "stale_unsent", stage="stale", n=6, scope_key=scope_key
            ),
        },
    )
    _write_raw_ledger(store, _canonical(v1))
    migrated = cs.ContinuityStore(cred)
    state = migrated.load()
    assert state["operations"]["uploading"]["possibly_sent"] is True
    assert state["operations"]["pending_low"]["possibly_sent"] is True
    assert state["operations"]["pending_high"]["possibly_sent"] is True
    assert state["operations"]["failed_sent"]["possibly_sent"] is True
    assert state["operations"]["canceled_sent"]["possibly_sent"] is True
    assert state["operations"]["failed_unsent"]["possibly_sent"] is False
    assert state["operations"]["canceled_unsent"]["possibly_sent"] is False
    assert state["operations"]["stale_unsent"]["possibly_sent"] is False

    migrated.retire_operations(["uploading"])
    new_snapshot = "e" * 32
    new_sha = "e" * 64
    new_name = f"kgm-backup-20261231T120000Z-{new_snapshot}.kgmbackup"
    migrated.begin_operation(
        "newer", kind="backup", category="webdav", target=TARGET,
        config_generation=C, trigger="manual",
    )
    migrated.freeze_operation(
        "newer", snapshot_id=new_snapshot, n=8, package_sha256=new_sha,
        package_size=10, target_name=new_name, lineage_id=F,
    )
    migrated.mark_uploading(
        "newer", package_sha256=new_sha, package_size=10, target_name=new_name
    )
    migrated.record_upload_proof(
        "newer", remote_name=new_name, remote_size=10, remote_sha256=new_sha
    )
    state = migrated.load()
    assert state["operations"]["uploading"]["stage"] == "stale"
    assert state["operations"]["pending_low"]["stage"] == "superseded"
    assert state["operations"]["pending_high"]["stage"] == "pending_result"
    for op_id in (
        "uploading",
        "pending_low",
        "pending_high",
        "failed_sent",
        "canceled_sent",
    ):
        assert cs.is_operation_unresolved(state["operations"][op_id]) is True
    assert cs.is_operation_unresolved(state["operations"]["failed_unsent"]) is False
    assert cs.is_operation_unresolved(state["operations"]["canceled_unsent"]) is False
    assert cs.is_operation_unresolved(state["operations"]["stale_unsent"]) is False
    assert cs.is_operation_unresolved(state["operations"]["confirmed"]) is False

    # Rotate archive generation so the old scope no longer matches current,
    # then add 144 pending operations in the new scope beyond the 128 limit.
    new_family = "f2" + "0" * 30
    migrated.sync_archive(new_family, observed_n=10)
    for index in range(144):
        migrated.begin_operation(
            f"bulk-{index}",
            kind="backup",
            category="webdav",
            target=TARGET,
            config_generation=C,
            trigger="manual",
        )
    final_state = migrated.load()
    assert len(final_state["operations"]) > 128
    for op_id in (
        "uploading",
        "pending_low",
        "pending_high",
        "failed_sent",
        "canceled_sent",
    ):
        assert op_id in final_state["operations"]
        assert final_state["operations"][op_id]["scope_key"] == scope_key
    assert scope_key in final_state["scopes"]
    assert migrated.path.stat().st_size <= cs.MAX_LEDGER_BYTES


def test_two_store_instances_serialize_updates_without_lost_facts(tmp_path):
    cred = tmp_path / "cred"
    seed = cs.ContinuityStore(cred)
    seed.sync_archive(F, observed_n=5)
    target = cs.target_key("webdav", "https://dav.example/backup/", "teacher")
    config = "c" * 32
    seed.mark_config_pending(
        "webdav", old_generation=None, new_generation=config, target=target
    )
    seed.complete_config_transition(
        "webdav", new_generation=config, target=target
    )
    store_a = cs.ContinuityStore(cred)
    store_b = cs.ContinuityStore(cred)
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(store, tag):
        try:
            barrier.wait(5.0)
            for index in range(12):
                snapshot = hashlib.sha256(
                    f"{tag}-{index}".encode()
                ).hexdigest()[:32]
                store.record_verified_package(
                    "webdav",
                    target,
                    config,
                    snapshot_id=snapshot,
                    package_sha256=hashlib.sha256(
                        f"sha-{tag}-{index}".encode()
                    ).hexdigest(),
                    package_size=10 + index,
                    family_id=F,
                    change_seq=5 + index,
                    created_at="2026-12-31T12:00:00+00:00",
                )
        except BaseException as exc:  # noqa: BLE001 - test capture
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(store_a, "a")),
        threading.Thread(target=worker, args=(store_b, "b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20.0)
    assert not errors
    facts = cs.ContinuityStore(cred).scope_facts("webdav", target, config)
    assert len(facts["verified_packages"]) == 24
    expected = {
        hashlib.sha256(f"{tag}-{index}".encode()).hexdigest()[:32]
        for tag in ("a", "b")
        for index in range(12)
    }
    assert set(facts["verified_packages"]) == expected


def test_descriptor_pending_operations_are_not_pruned_and_bounded_state_keeps_them(tmp_path):
    store = cs.ContinuityStore(tmp_path / "cred")
    store.sync_archive(F, observed_n=5)
    target = cs.target_key("webdav", "https://dav.example/backup/", "teacher")
    config = "p" * 32
    store.mark_config_pending("webdav", old_generation=None, new_generation=config, target=target)
    store.complete_config_transition("webdav", new_generation=config, target=target)
    # More unresolved intent/frozen ops than the soft 128 limit are all kept.
    for index in range(132):
        store.begin_operation(
            f"intent-{index}", kind="backup", category="webdav",
            target=target, config_generation=config, trigger="manual",
        )
    state = store.load()
    for index in range(132):
        assert f"intent-{index}" in state["operations"]
    # A descriptor-pending confirmed package survives many later successes.
    sha = "a" * 64
    snapshot = "a" * 32
    name = f"kgm-backup-20261231T120000Z-{snapshot}.kgmbackup"
    store.begin_operation(
        "pending-desc", kind="backup", category="webdav", target=target,
        config_generation=config, trigger="manual",
    )
    store.freeze_operation(
        "pending-desc", snapshot_id=snapshot, n=6, package_sha256=sha,
        package_size=10, target_name=name, lineage_id=F,
    )
    store.mark_uploading("pending-desc", package_sha256=sha, package_size=10, target_name=name)
    store.record_package_proof(
        "pending-desc", remote_name=name, remote_size=10, remote_sha256=sha,
        descriptor_required=True,
    )
    assert store.operation_detail("pending-desc")["descriptor_state"] == "pending"
    assert len(store.load()["operations"]) >= 133
    assert store.path.stat().st_size <= cs.MAX_LEDGER_BYTES
