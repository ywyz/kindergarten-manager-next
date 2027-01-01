"""WD3 G2-03 real host wiring tests over synthetic loopback HTTPS."""

from __future__ import annotations

import hashlib
import sqlite3
import ssl
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

import backup_chain as bc
import continuity_actions
import continuity_relations as relations
import continuity_store as cs
import maintenance_host as mh
import webdav_backup as wb
import webdav_credentials as wc
from app.local import continuity as continuity_state
from app.local import profile_service
from app.local.backup_snapshot import SnapshotService
from app.local.normalize import normalize_initialization
from app.local.runtime import LocalRuntime
from test_wd3_webdav import (
    build_plaintext_package,
    collection,
    make_descriptor,
    package_name,
    running_server,
    sid,
)


def init_runtime(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    runtime = LocalRuntime(root / "data", credential_root=root / "app-cred")
    runtime.prepare()
    session = runtime.session()
    try:
        profile_service.initialize(
            session,
            normalize_initialization(
                request_id="77777777-7777-4777-8777-777777777777",
                display_name="WD3 宿主教师",
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date="2026-09-07",
                end_date="2026-10-30",
                school_name="WD3 合成幼儿园",
            ),
            as_of_date=date(2026, 9, 8),
        )
        session.commit()
    finally:
        session.close()
    return runtime, SnapshotService(
        runtime,
        app_version="WD3-G2-03-test",
        source_identity={"fixture": "wd3-host"},
    )


def edit_local(ctx, display_name: str) -> int:
    """Make one synthetic real local business change and advance local N."""
    db_path = Path(ctx["runtime"].db_path)
    connection = sqlite3.connect(str(db_path), timeout=10)
    try:
        row = connection.execute(
            "SELECT change_seq FROM local_continuity_state"
        ).fetchone()
        assert row is not None
        new_n = int(row[0]) + 1
        from datetime import datetime, timezone

        stamp = (
            datetime.now(timezone.utc)
            .replace(tzinfo=None)
            .strftime("%Y-%m-%d %H:%M:%S.%f")
        )
        connection.execute(
            "UPDATE local_profile SET display_name = ?, updated_at = ?",
            (display_name, stamp),
        )
        connection.execute(
            "UPDATE local_continuity_state SET change_seq = ?, "
            "last_change_at = ?, changed_modules_json = ?",
            (new_n, stamp, '["test.fixture"]'),
        )
        connection.commit()
        return new_n
    finally:
        connection.close()


def wait_op(host, ref_or_id, timeout=20.0):
    op_id = ref_or_id.get("operation_id") if isinstance(ref_or_id, dict) else ref_or_id
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with host._lock:
            op = host._ops.get(op_id)
            if op is not None and op.get("phase") in (
                "completed",
                "error",
                "cancelled",
                "downloaded",
                "preview",
            ):
                return dict(op)
        time.sleep(0.01)
    raise AssertionError("operation timeout")


@contextmanager
def real_host(tmp_path: Path, *, restore=False):
    (tmp_path / "server").mkdir(exist_ok=True)
    with running_server(tmp_path / "server") as (state, cert, port):
        runtime, backup = init_runtime(tmp_path / "runtime")
        endpoint_store = wc.WebdavCredentialStore(tmp_path / "webdav-cred")
        endpoint_store.save(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password,
        )
        ledger = cs.ContinuityStore(tmp_path / "continuity-cred")
        trust = ssl.create_default_context(cafile=str(cert))

        def factory(endpoint):
            return wb.WebdavClient(
                endpoint,
                ssl_context=trust,
                connect_timeout=5.0,
                io_timeout=5.0,
                operation_timeout=30.0,
                rate_bytes_per_second=0,
            )

        restore_core = None
        if restore:
            from app.local.restore_service import RestoreCore

            restore_core = RestoreCore(
                runtime,
                app_version="WD3-G2-03-test",
                source_identity={"fixture": "wd3-host"},
            )
        host = mh.MaintenanceHost(
            backup_service=backup,
            restore_core=restore_core,
            app_version="WD3-G2-03-test",
            source_identity={"fixture": "wd3-host"},
            webdav_store=endpoint_store,
            webdav_client_factory=factory,
            webdav_work_root=tmp_path / "work",
            schedule_store=bc.ScheduleStore(tmp_path / "schedule-cred"),
            continuity_store=ledger,
        )
        ctx = {
            "tmp_path": tmp_path,
            "state": state,
            "cert": cert,
            "port": port,
            "runtime": runtime,
            "backup": backup,
            "store": endpoint_store,
            "ledger": ledger,
            "host": host,
            "factory": factory,
            "restore_core": restore_core,
        }
        try:
            yield ctx
        finally:
            host.retire()
            runtime.dispose()


def wait_check(host, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = host.wait_webdav_check(timeout=0.2)
        if status.get("state") in (
            "complete",
            "blocked",
            "error",
            "cancelled",
            "invalidated",
        ):
            return status
    raise AssertionError("check timeout")


def _methods(state):
    return [item["method"] for item in state.requests]


def _target_config(host):
    endpoint = host.webdav_store.load()
    return (
        cs.target_key("webdav", endpoint.url, endpoint.username),
        host._endpoint_config_generation(endpoint, host.webdav_store),
    )


def publish_root(host, state):
    host.grant_webdav_continuity_consent()
    wait_check(host)
    host.confirm_webdav_empty_target_root()
    assert wait_check(host)["classification"] == "safe_same_source"
    op = wait_op(
        host,
        host.start_webdav_backup(
            request_id=f"root-{time.monotonic_ns()}",
            password=None,
            explicit_plaintext=True,
        ),
    )
    assert op["phase"] == "completed", op
    assert op.get("_descriptor_state") == "complete", op
    check = wait_check(host)
    assert check["classification"] == "safe_same_source", check
    return op


def create_package(ctx, name: str, *, parent: dict | None = None):
    path = Path(ctx["tmp_path"]) / f"{name}.kgmbackup"
    spec = (
        continuity_state.SnapshotSourceSpec(
            state="parent",
            parent_snapshot_id=parent["snapshot_id"],
            parent_package_sha256=parent["package_sha256"],
        )
        if parent
        else continuity_state.SnapshotSourceSpec(state="root")
    )
    snapshot = ctx["backup"].create(
        path,
        password=None,
        cancel=threading.Event(),
        snapshot_source=spec,
    )
    return path, snapshot


def publish_remote_package(ctx, path: Path, snapshot):
    client = ctx["factory"](ctx["store"].load())
    created_at = str(snapshot.manifest["created_at"])
    uploaded = client.upload(
        path,
        snapshot.snapshot_id,
        created_at=created_at,
        cancel=threading.Event(),
    )
    assert uploaded.verified is True and uploaded.name == uploaded.proof_name
    target, config = _target_config(ctx["host"])
    facts = ctx["ledger"].scope_facts("webdav", target, config)
    alias = facts["device_alias"]["alias"]
    spec = snapshot.snapshot_source
    source = {"state": spec.state}
    if spec.state == "parent":
        source["parent_snapshot_id"] = spec.parent_snapshot_id
        source["parent_package_sha256"] = spec.parent_package_sha256
    descriptor = continuity_actions.descriptor_for_snapshot(
        snapshot_id=snapshot.snapshot_id,
        family_id=snapshot.lineage_id,
        device_id=alias,
        created_at=created_at,
        package_name=uploaded.name,
        package_bytes=int(snapshot.size),
        package_sha256=snapshot.sha256,
        source=source,
    )
    client.publish_descriptor(uploaded.name, descriptor, cancel=threading.Event())
    return {
        "name": uploaded.name,
        "snapshot": snapshot,
        "path": path,
        "sha256": snapshot.sha256,
        "size": int(snapshot.size),
        "point": {
            "snapshot_id": snapshot.snapshot_id,
            "package_sha256": snapshot.sha256,
            "change_seq": int(snapshot.change_seq),
        },
    }


def test_consent_empty_root_and_real_publish_with_descriptor(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host = ctx["state"], ctx["host"]
        host.start_startup_check()
        blocked = wait_check(host)
        assert blocked["classification"] in {"needs_wd3", "blocked"}
        assert set(_methods(state)) <= {"PROPFIND"}
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_webdav_backup(
                request_id="before-consent",
                password=None,
                explicit_plaintext=True,
            )
        assert caught.value.code == "WEBDAV_CONSENT_REQUIRED"
        assert set(_methods(state)) <= {"PROPFIND"}

        granted = host.grant_webdav_continuity_consent()
        assert granted["consented"] is True
        assert granted["alias"]
        unconfirmed = wait_check(host)
        assert unconfirmed["classification"] == "needs_wd3"
        assert set(_methods(state)) <= {"PROPFIND"}
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_webdav_backup(
                request_id="unconfirmed-root",
                password=None,
                explicit_plaintext=True,
            )
        assert caught.value.code in {
            "WEBDAV_CHECK_BLOCKED",
            "WEBDAV_CONSENT_REQUIRED",
        }

        confirmed = host.confirm_webdav_empty_target_root()
        assert confirmed["empty_root_confirmed"] is True
        ready = wait_check(host)
        assert ready["classification"] == "safe_same_source", ready
        state.requests.clear()
        ref = host.start_webdav_backup(
            request_id="root-publish",
            password=None,
            explicit_plaintext=True,
        )
        op = wait_op(host, ref)
        assert op["phase"] == "completed", op
        assert op.get("_descriptor_state") == "complete"
        names = sorted(p.name for p in collection(state).iterdir())
        assert len(names) == 2
        assert any(name.endswith(".continuity.json") for name in names)
        pkg = next(n for n in names if n.endswith(".kgmbackup"))
        desc = pkg + ".continuity.json"
        raw_desc = (collection(state) / desc).read_bytes()
        parsed = relations.parse_descriptor(raw_desc, expected_package_name=pkg)
        target, config = _target_config(host)
        facts = ctx["ledger"].scope_facts("webdav", target, config)
        assert parsed.family_id == ctx["ledger"].load()["profile_id"]
        assert parsed.device_id == facts["device_alias"]["alias"]
        assert parsed.parents == ()
        methods = _methods(state)
        assert "PUT" in methods and "MOVE" in methods and "GET" in methods
        requests = state.requests
        put_partial = next(
            r for r in requests if r["method"] == "PUT" and "partial" in r["path"]
        )
        assert put_partial["headers"].get("if-none-match") == "*"
        move = next(r for r in requests if r["method"] == "MOVE")
        assert move["headers"].get("overwrite") == "F"
        desc_puts = [
            r for r in requests
            if r["method"] == "PUT" and r["path"].endswith(".continuity.json")
        ]
        assert desc_puts and desc_puts[0]["headers"].get("if-none-match") == "*"
        assert any(
            r["method"] == "GET" and r["path"].endswith(".continuity.json")
            for r in requests
        )
        move_index = next(
            index
            for index, item in enumerate(requests)
            if item["method"] == "MOVE"
        )
        final_gets_after_move = [
            item
            for item in requests[move_index + 1 :]
            if item["method"] == "GET" and item["path"].endswith(pkg)
        ]
        assert len(final_gets_after_move) == 1, final_gets_after_move
        # Explicit source root, own published root, K frozen, manual never plan.
        assert facts["coverage"]["k"] == 0
        assert facts["base"]["snapshot_id"] == parsed.snapshot_id
        assert facts["inherited_point"]["snapshot_id"] == parsed.snapshot_id
        assert facts["own_published"] == [parsed.snapshot_id]
        assert len(facts["verified_packages"]) == 1
        assert ctx["ledger"].load()["plan_success"] is None
        # Wait for the post-publish check so the loopback test is deterministic.
        assert wait_check(host)["classification"] == "safe_same_source"


def test_non_empty_unconfirmed_and_unsaved_and_old_unresolved_block(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host = ctx["state"], ctx["host"]
        target, config = _target_config(host)
        put_pkg = collection(state) / package_name(sid(1))
        build_plaintext_package(put_pkg, b"legacy-remote")
        host.grant_webdav_continuity_consent()
        blocked = wait_check(host)
        assert blocked["classification"] == "needs_wd3"
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.confirm_webdav_empty_target_root()
        assert caught.value.code == "WEBDAV_ROOT_UNVERIFIED"
        with pytest.raises(mh.MaintenanceHostError):
            host.start_webdav_backup(
                request_id="nonempty", password=None, explicit_plaintext=True
            )
        assert [m for m in _methods(state) if m in {"PUT", "MOVE", "DELETE"}] == []
        put_pkg.unlink()
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        ready = wait_check(host)
        assert ready["classification"] == "safe_same_source", ready
        host.set_continuity_unsaved_input(True)
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_webdav_backup(
                request_id="unsaved", password=None, explicit_plaintext=True
            )
        assert caught.value.code == "CONTINUITY_UNSAVED_INPUT"
        host.set_continuity_unsaved_input(False)
        ledger = ctx["ledger"]
        snap = "a" * 32
        sha = "a" * 64
        name = f"kgm-backup-20261231T120000Z-{snap}.kgmbackup"
        ledger.begin_operation(
            "old-sent",
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="manual",
        )
        ledger.freeze_operation(
            "old-sent",
            snapshot_id=snap,
            n=0,
            package_sha256=sha,
            package_size=10,
            target_name=name,
            lineage_id=ledger.load()["profile_id"],
        )
        ledger.mark_uploading(
            "old-sent", package_sha256=sha, package_size=10, target_name=name
        )
        ledger.retire_operations(["old-sent"])
        assert ledger.load()["operations"]["old-sent"]["stage"] == "stale"
        assert cs.is_operation_unresolved(ledger.load()["operations"]["old-sent"])
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_webdav_backup(
                request_id="blocked-pending",
                password=None,
                explicit_plaintext=True,
            )
        assert caught.value.code == "WEBDAV_PUBLISH_PENDING"


def test_cold_reopen_requires_explicit_verification_and_rechecks_actual_bytes(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host = ctx["state"], ctx["host"]
        publish_root(host, state)
        root_name = next(
            p.name for p in collection(state).iterdir() if p.name.endswith(".kgmbackup")
        )
        root_path = collection(state) / root_name
        with root_path.open("rb") as handle:
            handle.seek(32)
            original_byte = handle.read(1)
        assert len(original_byte) == 1
        host.retire()
        state.requests.clear()
        # Cold reopen with a fresh host/ledger object, same roots/credentials.
        ledger2 = cs.ContinuityStore(tmp_path / "continuity-cred")
        host2 = mh.MaintenanceHost(
            backup_service=ctx["backup"],
            restore_core=None,
            app_version="WD3-G2-03-test",
            source_identity={"fixture": "wd3-host"},
            webdav_store=ctx["store"],
            webdav_client_factory=ctx["factory"],
            webdav_work_root=tmp_path / "work-cold",
            continuity_store=ledger2,
        )
        try:
            host2.start_startup_check()
            blocked = wait_check(host2)
            assert blocked["classification"] == "needs_wd3", blocked
            assert blocked["reason"] == "REMOTE_CONTENT_UNVERIFIED"
            # Consent persisted, descriptors may be read; no package GET.
            assert not any(
                r["method"] == "GET" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host2.start_webdav_backup(
                    request_id="cold-unverified",
                    password=None,
                    explicit_plaintext=True,
                )
            assert caught.value.code == "WEBDAV_CHECK_BLOCKED"
            # Same-name, same-size replacement must not be accepted as proof.
            def flip_byte():
                with root_path.open("r+b") as handle:
                    handle.seek(32)
                    current = handle.read(1)
                    handle.seek(32)
                    handle.write(bytes([current[0] ^ 0xFF]))

            flip_byte()
            # The listing size is unchanged; explicit verification reads bytes.
            verified = host2.verify_webdav_remote_package(root_name, password=None)
            assert verified["verified"] is False
            assert verified["state"] == "pending"
            assert any(
                r["method"] == "GET" and r["path"].endswith(root_name)
                for r in state.requests
            )
            assert any(
                item["state"] == "pending" for item in verified["packages"]
            )
            # No write of any kind was issued during check/verification.
            assert not any(
                r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
                for r in state.requests
            )
            # Restore original bytes and explicitly verify all required points.
            with root_path.open("r+b") as handle:
                handle.seek(32)
                handle.write(original_byte)
            state.requests.clear()
            ok = host2.verify_webdav_remote_package(None, password=None)
            assert ok["verified"] is True, ok
            assert ok["state"] == "verified"
            assert ok["check"]["classification"] == "safe_same_source", ok["check"]
            assert any(
                r["method"] == "GET" and r["path"].endswith(root_name)
                for r in state.requests
            )
            # A valid same-source successor is now publishable manually.
            state.requests.clear()
            edit_local(ctx, "冷开后教师")
            edit_local(ctx, "冷开后教师二")
            op = wait_op(
                host2,
                host2.start_webdav_backup(
                    request_id="cold-publish",
                    password=None,
                    explicit_plaintext=True,
                ),
            )
            assert op["phase"] == "completed", op
            assert wait_check(host2)["classification"] == "safe_same_source"
            names = sorted(p.name for p in collection(state).iterdir())
            assert len(names) == 4
            assert not any(
                r["method"] == "POST" for r in state.requests
            )
            # Manual success never records automatic plan success.
            assert ledger2.load()["plan_success"] is None
            # If the remote file is then changed same-size, the pre-publish
            # gate re-reads actual bytes and stops before any write.
            root_remote = collection(state) / root_name
            with root_remote.open("r+b") as handle:
                handle.seek(32)
                current = handle.read(1)
                handle.seek(32)
                handle.write(bytes([current[0] ^ 0xFF]))
            state.requests.clear()
            edit_local(ctx, "再次本地保存")
            blocked_op = wait_op(
                host2,
                host2.start_webdav_backup(
                    request_id="tamper-blocked",
                    password=None,
                    explicit_plaintext=True,
                ),
            )
            assert blocked_op["phase"] == "error", blocked_op
            assert not any(r["method"] in {"PUT", "MOVE"} for r in state.requests)
        finally:
            host2.retire()


def test_descriptor_failure_keeps_package_then_reconciles_descriptor_only(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        assert wait_check(host)["classification"] == "safe_same_source"
        state.requests.clear()
        from app.local import backup_format as _fmt  # noqa: F401

        with patch.object(
            wb.WebdavClient,
            "publish_descriptor",
            side_effect=wb.WebdavError(
                "WEBDAV_DESCRIPTOR_COLLISION", "synthetic descriptor collision"
            ),
        ):
            op = wait_op(
                host,
                host.start_webdav_backup(
                    request_id="desc-fail",
                    password=None,
                    explicit_plaintext=True,
                ),
            )
        assert op["phase"] == "completed", op
        assert op.get("_descriptor_state") == "failed"
        target, config = _target_config(host)
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["coverage"]["k"] == 0
        assert len(facts["verified_packages"]) == 1
        assert facts["base"] is None
        assert facts["inherited_point"] is None
        detail = ledger.operation_detail(op["operation_id"])
        assert detail["package_verified"] is True
        assert detail["descriptor_state"] == "failed"
        assert detail["relation_state"] == "pending"
        assert cs.is_operation_unresolved(detail) is True
        wait_check(host)
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_webdav_backup(
                request_id="blocked-by-desc",
                password=None,
                explicit_plaintext=True,
            )
        assert caught.value.code in {
            "WEBDAV_PUBLISH_PENDING",
            "WEBDAV_CHECK_BLOCKED",
            "WEBDAV_CHECK_PENDING",
        }
        state.requests.clear()
        reconciled = host.reconcile_webdav_pending_operation(op["operation_id"])
        assert reconciled["state"] == "confirmed", reconciled
        # Only the descriptor was created/read; no package upload or overwrite.
        assert not any(
            r["method"] == "MOVE" for r in state.requests
        )
        package_writes = [
            r for r in state.requests
            if r["method"] == "PUT" and r["path"].endswith(".kgmbackup")
        ]
        assert package_writes == []
        assert any(
            r["method"] == "PUT" and r["path"].endswith(".continuity.json")
            for r in state.requests
        )
        detail = ledger.operation_detail(op["operation_id"])
        assert detail["descriptor_state"] == "complete"
        assert detail["relation_state"] == "complete"
        assert cs.is_operation_unresolved(detail) is False
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["coverage"]["k"] == 0
        assert facts["base"]["snapshot_id"] == detail["frozen"]["snapshot_id"]
        assert (
            facts["inherited_point"]["snapshot_id"]
            == detail["frozen"]["snapshot_id"]
        )


def test_proof_write_failure_does_not_settle_k_then_reconcile_no_resend(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        assert wait_check(host)["classification"] == "safe_same_source"
        state.requests.clear()
        original = ledger.record_upload_proof

        def fail_once(*args, **kwargs):
            raise OSError("isolated proof write fault")

        with patch.object(ledger, "record_upload_proof", side_effect=fail_once):
            op = wait_op(
                host,
                host.start_webdav_backup(
                    request_id="proof-write-fail",
                    password=None,
                    explicit_plaintext=True,
                ),
            )
        assert op["phase"] == "completed", op
        target, config = _target_config(host)
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["coverage"]["k"] is None
        assert facts["verified_packages"] == {}
        detail = ledger.operation_detail(op["operation_id"])
        assert detail["stage"] == "pending_result"
        assert detail["package_verified"] is False
        assert detail["possibly_sent"] is True
        assert ledger.load()["plan_success"] is None
        # Next publish is blocked until the original operation is audited.
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_webdav_backup(
                request_id="blocked-proof",
                password=None,
                explicit_plaintext=True,
            )
        assert caught.value.code == "WEBDAV_PUBLISH_PENDING"
        # The package is already remote; reconcile must not resend it.
        state.requests.clear()
        reconciled = host.reconcile_webdav_pending_operation(op["operation_id"])
        assert reconciled["state"] == "confirmed", reconciled
        assert not any(r["method"] == "MOVE" for r in state.requests)
        assert [
            r for r in state.requests
            if r["method"] == "PUT" and r["path"].endswith(".kgmbackup")
        ] == []
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["coverage"]["k"] == 0
        assert len(facts["verified_packages"]) == 1
        detail = ledger.operation_detail(op["operation_id"])
        assert detail["package_verified"] is True
        assert detail["descriptor_state"] == "complete"
        assert detail["relation_state"] == "complete"
        assert host._webdav_series_head(ctx["store"]) == detail["frozen"]["target_name"]
        package_gets = [
            r
            for r in state.requests
            if r["method"] == "GET" and r["path"].endswith(".kgmbackup")
        ]
        # One original reconcile round must not stream the same object thrice.
        assert len(package_gets) == 1, package_gets


def test_remote_verify_unknown_model_and_new_branch_blocks_publish(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        target, config = _target_config(host)
        root_point = ledger.scope_facts("webdav", target, config)["inherited_point"]
        edit_local(ctx, "分支本机")
        p1 = publish_remote_package(
            ctx, *create_package(ctx, "branch-p1", parent=root_point)
        )
        # Add a real third object via direct file replacement; check blocks.
        state.requests.clear()
        extra_name = package_name(sid(77))
        build_plaintext_package(collection(state) / extra_name, b"foreign")
        assert host.verify_webdav_remote_package(None, password=None)["verified"] is False
        blocked = wait_check(host)
        assert blocked["classification"] == "needs_wd3"
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE"}
            for r in state.requests
        )
        assert p1["point"]["snapshot_id"]


def test_scheduled_publish_requires_verified_proof_and_manual_never_moves_plan(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        schedule = bc.BackupSchedule(
            enabled=True,
            destination="webdav",
            revision=5,
            encrypted=False,
            interval_hours=1,
            policy_generation="policy-5",
        )
        host.schedule_store.save(schedule)
        host.start_startup_check()
        assert wait_check(host)["classification"] == "safe_same_source"
        edit_local(ctx, "定时计划前保存")
        state.requests.clear()
        plan = host._run_schedule_tick(now=datetime.now(timezone.utc))
        assert plan is not None and plan["mode"] == "full", (
            plan,
            host._schedule_last_plan,
        )
        scheduled_ops = [
            op for op in host._ops.values()
            if op.get("_scheduled") and op.get("kind") == "backup"
        ]
        assert len(scheduled_ops) == 1
        op = wait_op(host, scheduled_ops[0]["operation_id"])
        assert op["phase"] == "completed", op
        loaded = host.schedule_store.load()
        assert loaded.last_success_name == op["_webdav_version"]
        assert loaded.failure_count == 0
        ledger_plan = ledger.load()["plan_success"]
        assert ledger_plan["name"] == loaded.last_success_name
        assert ledger_plan["destination"] == "webdav"
        detail = ledger.operation_detail(op["operation_id"])
        assert detail["trigger"] == "scheduled"
        assert detail["plan_revision"] == 5
        assert detail["host_id"] == host._host_instance_id
        assert detail["check_id"] == op["_ledger_check_id"]
        assert detail["package_verified"] is True
        assert detail["relation_state"] == "complete"
        target, config = _target_config(host)
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["coverage"]["k"] == detail["n"]
        assert wait_check(host)["classification"] == "safe_same_source"
        # Manual success advances the upload point/series but never the plan.
        plan_before = host.schedule_store.load()
        edit_local(ctx, "手动保存")
        state.requests.clear()
        manual = wait_op(
            host,
            host.start_webdav_backup(
                request_id="manual-after-plan",
                password=None,
                explicit_plaintext=True,
            ),
        )
        assert manual["phase"] == "completed", manual
        plan_after = host.schedule_store.load()
        assert plan_after.last_success_name == plan_before.last_success_name
        assert plan_after.last_success_at == plan_before.last_success_at
        assert ledger.load()["plan_success"] == ledger_plan
        facts = ledger.scope_facts("webdav", target, config)
        manual_detail = ledger.operation_detail(manual["operation_id"])
        assert manual_detail["trigger"] == "manual"
        assert manual_detail["plan_revision"] is None
        assert facts["coverage"]["k"] == manual_detail["n"]
        assert manual_detail["n"] > detail["n"]


def test_third_point_during_publish_does_not_establish_base(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        assert wait_check(host)["classification"] == "safe_same_source"
        original = wb.WebdavClient.publish_descriptor

        def publish_then_third(self, _package_name, descriptor, cancel=None):
            result = original(self, _package_name, descriptor, cancel=cancel)
            extra = collection(state) / package_name(sid(66))
            build_plaintext_package(extra, b"third-point-during-publish")
            return result

        state.requests.clear()
        with patch.object(
            wb.WebdavClient, "publish_descriptor", publish_then_third
        ):
            op = wait_op(
                host,
                host.start_webdav_backup(
                    request_id="third-during-publish",
                    password=None,
                    explicit_plaintext=True,
                ),
            )
        assert op["phase"] == "completed", op
        assert op.get("_descriptor_state") == "complete"
        assert op.get("_continuity_third_point") is True
        target, config = _target_config(host)
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["coverage"]["k"] == 0
        assert len(facts["verified_packages"]) == 1
        assert facts["base"] is None
        assert facts["inherited_point"] is None


def test_reconcile_missing_descriptor_refuses_replaced_same_length_package(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        assert wait_check(host)["classification"] == "safe_same_source"
        with patch.object(
            wb.WebdavClient,
            "publish_descriptor",
            side_effect=wb.WebdavError(
                "WEBDAV_DESCRIPTOR_UNAVAILABLE", "synthetic descriptor 503"
            ),
        ):
            op = wait_op(
                host,
                host.start_webdav_backup(
                    request_id="desc-503",
                    password=None,
                    explicit_plaintext=True,
                ),
            )
        assert op["phase"] == "completed", op
        assert op.get("_descriptor_state") == "failed"
        target, config = _target_config(host)
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["coverage"]["k"] == 0
        assert facts["base"] is None
        assert facts["inherited_point"] is None
        package = next(
            p for p in collection(state).iterdir() if p.name.endswith(".kgmbackup")
        )
        original_size = package.stat().st_size
        with package.open("r+b") as handle:
            handle.seek(original_size - 1)
            last = handle.read(1)
            handle.seek(original_size - 1)
            handle.write(bytes([last[0] ^ 0xFF]))
        assert package.stat().st_size == original_size
        host.retire()
        ledger2 = cs.ContinuityStore(tmp_path / "continuity-cred")
        host2 = mh.MaintenanceHost(
            backup_service=ctx["backup"],
            restore_core=None,
            app_version="WD3-G2-03-test",
            source_identity={"fixture": "wd3-host"},
            webdav_store=ctx["store"],
            webdav_client_factory=ctx["factory"],
            webdav_work_root=tmp_path / "work-reconcile-wrong",
            continuity_store=ledger2,
        )
        try:
            state.requests.clear()
            reconciled = host2.reconcile_webdav_pending_operation(
                op["operation_id"]
            )
            assert reconciled["state"] != "confirmed", reconciled
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".continuity.json")
                for r in state.requests
            )
            assert not any(r["method"] == "MOVE" for r in state.requests)
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            assert any(
                r["method"] == "GET" and r["path"].endswith(package.name)
                for r in state.requests
            )
            assert not list(collection(state).glob("*.continuity.json"))
            facts = ledger2.scope_facts("webdav", target, config)
            assert facts["coverage"]["k"] == 0
            assert len(facts["verified_packages"]) == 1
            assert facts["base"] is None
            assert facts["inherited_point"] is None
            detail = ledger2.operation_detail(op["operation_id"])
            assert detail["descriptor_state"] != "complete"
            assert cs.is_operation_unresolved(detail) is True
        finally:
            host2.retire()


def test_healthy_publish_reads_new_package_once_after_move_and_only_required_origins(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        assert wait_check(host)["classification"] == "safe_same_source"
        state.requests.clear()
        root_op = wait_op(
            host,
            host.start_webdav_backup(
                request_id="healthy-root",
                password=None,
                explicit_plaintext=True,
            ),
        )
        assert root_op["phase"] == "completed", root_op
        assert wait_check(host)["classification"] == "safe_same_source"
        root_name = root_op["_webdav_version"]
        with state.lock:
            root_requests = [dict(item) for item in state.requests]
        root_move = next(
            i for i, item in enumerate(root_requests) if item["method"] == "MOVE"
        )
        assert (
            len(
                [
                    item
                    for item in root_requests[root_move + 1 :]
                    if item["method"] == "GET"
                    and item["path"].endswith(root_name)
                ]
            )
            == 1
        )
        # Second publish: only the minimal required origin (base/parent root)
        # and this new package are streamed; no history rescan.
        edit_local(ctx, "健康第二点")
        state.requests.clear()
        child_op = wait_op(
            host,
            host.start_webdav_backup(
                request_id="healthy-child",
                password=None,
                explicit_plaintext=True,
            ),
        )
        assert child_op["phase"] == "completed", child_op
        assert wait_check(host)["classification"] == "safe_same_source"
        child_name = child_op["_webdav_version"]
        with state.lock:
            requests = [dict(item) for item in state.requests]
        package_gets = [
            item["path"]
            for item in requests
            if item["method"] == "GET" and item["path"].endswith(".kgmbackup")
        ]
        names = [path.rsplit("/", 1)[-1] for path in package_gets]
        assert names.count(root_name) == 1
        assert names.count(child_name) == 2  # preflight 404 + final real readback
        child_move = next(
            i for i, item in enumerate(requests) if item["method"] == "MOVE"
        )
        child_after = [
            item
            for item in requests[child_move + 1 :]
            if item["method"] == "GET" and item["path"].endswith(child_name)
        ]
        assert len(child_after) == 1
        detail = ledger.operation_detail(child_op["operation_id"])
        assert detail["package_verified"] is True
        assert detail["descriptor_state"] == "complete"
        assert detail["relation_state"] == "complete"
