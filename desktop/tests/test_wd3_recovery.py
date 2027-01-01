"""WD3 G2-03 cold-reopen unresolved operation reconciliation tests."""

from __future__ import annotations

import threading

from unittest.mock import patch

import pytest
from datetime import datetime, timezone
from pathlib import Path

import backup_chain as bc
import continuity_store as cs
import maintenance_host as mh
import webdav_backup as wb
from test_wd3_host import (
    _methods,
    _target_config,
    real_host,
    wait_check,
    wait_op,
)
from test_wd3_webdav import package_name, sid
from app.local import continuity as continuity_state


def _publish_root(host, state):
    host.grant_webdav_continuity_consent()
    wait_check(host)
    host.confirm_webdav_empty_target_root()
    assert wait_check(host)["classification"] == "safe_same_source"
    op = wait_op(
        host,
        host.start_webdav_backup(
            request_id="root", password=None, explicit_plaintext=True
        ),
    )
    assert op["phase"] == "completed"
    wait_check(host)
    names = [p.name for p in state.root.joinpath("dav").iterdir()]
    return next(name for name in names if name.endswith(".kgmbackup"))


def test_cold_reopen_reconciles_original_package_and_missing_stays_pending(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        root_name = _publish_root(host, state)
        target, config = _target_config(host)
        facts = ledger.scope_facts("webdav", target, config)
        inherited = facts["inherited_point"]
        runtime, backup = ctx["runtime"], ctx["backup"]
        # Create a real successor package with explicit parent source.
        pkg_path = tmp_path / "second.kgmbackup"
        snapshot = backup.create(
            pkg_path,
            password=None,
            cancel=threading.Event(),
            snapshot_source=continuity_state.SnapshotSourceSpec(
                state="parent",
                parent_snapshot_id=inherited["snapshot_id"],
                parent_package_sha256=inherited["package_sha256"],
            ),
        )
        created_at = snapshot.manifest["created_at"]
        name = wb.remote_name_for(
            snapshot.snapshot_id, now=wb._coerce_utc(created_at)
        )
        ledger.begin_operation(
            "reopen-op",
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="manual",
        )
        ledger.freeze_operation(
            "reopen-op",
            snapshot_id=snapshot.snapshot_id,
            n=int(snapshot.change_seq),
            package_sha256=snapshot.sha256,
            package_size=snapshot.size,
            target_name=name,
            manifest_created_at=created_at,
            lineage_id=ledger.load()["profile_id"],
            snapshot_source={
                "state": "parent",
                "parent_snapshot_id": inherited["snapshot_id"],
                "parent_package_sha256": inherited["package_sha256"],
            },
        )
        ledger.mark_uploading(
            "reopen-op",
            package_sha256=snapshot.sha256,
            package_size=snapshot.size,
            target_name=name,
        )
        # Actually publish the frozen package remotely, then lose the proof.
        client = ctx["factory"](ctx["store"].load())
        uploaded = client.upload(
            pkg_path,
            snapshot.snapshot_id,
            created_at=created_at,
            cancel=threading.Event(),
        )
        assert uploaded.name == name and uploaded.verified is True
        ledger.record_upload_unproven("reopen-op", reason_code="LOST_PROOF")
        assert ledger.operation_detail("reopen-op")["stage"] == "pending_result"
        assert ledger.operation_detail("reopen-op")["possibly_sent"] is True

        # Fresh host/ledger instance same roots: unresolved blocks same target.
        host2 = mh.MaintenanceHost(
            backup_service=backup,
            restore_core=None,
            app_version="WD3-G2-03-test",
            source_identity={"fixture": "wd3-host"},
            webdav_store=ctx["store"],
            webdav_client_factory=ctx["factory"],
            webdav_work_root=tmp_path / "work2",
            continuity_store=cs.ContinuityStore(tmp_path / "continuity-cred"),
        )
        try:
            blocked = host2._unresolved_webdav_publish_operations_locked(
                host2._webdav_check_scope(ctx["store"].load(), ctx["store"])
            )
            assert any(item["operation_id"] == "reopen-op" for item in blocked)
            state.requests.clear()
            reconciled = host2.reconcile_webdav_pending_operation("reopen-op")
            assert reconciled["state"] == "confirmed", reconciled
            assert (
                cs.ContinuityStore(tmp_path / "continuity-cred")
                .operation_detail("reopen-op")["stage"]
                == "confirmed"
            )
            assert (
                cs.ContinuityStore(tmp_path / "continuity-cred")
                .operation_detail("reopen-op")["package_verified"]
                is True
            )
            assert (
                cs.ContinuityStore(tmp_path / "continuity-cred")
                .operation_detail("reopen-op")["descriptor_state"]
                == "complete"
            )
            # Reconcile only read/listed and created the missing descriptor;
            # no package resend or MOVE occurred.
            assert not any(m == "MOVE" for m in _methods(state))
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            assert any(
                r["method"] == "PUT" and r["path"].endswith(".continuity.json")
                for r in state.requests
            )
            # One explicit audit only; resolved op needs no further work.
            assert (
                host2.reconcile_webdav_pending_operation("reopen-op")["state"]
                == "resolved"
            )

            # A possibly-sent operation whose final object is absent stays
            # pending and is never re-uploaded automatically.
            ledger.begin_operation(
                "absent-op",
                kind="backup",
                category="webdav",
                target=target,
                config_generation=config,
                trigger="manual",
            )
            missing_name = package_name(sid(88))
            ledger.freeze_operation(
                "absent-op",
                snapshot_id=sid(88),
                n=1,
                package_sha256="8" * 64,
                package_size=99,
                target_name=missing_name,
                lineage_id=ledger.load()["profile_id"],
            )
            ledger.mark_uploading(
                "absent-op",
                package_sha256="8" * 64,
                package_size=99,
                target_name=missing_name,
            )
            ledger.record_upload_unproven("absent-op", reason_code="TIMEOUT")
            state.requests.clear()
            absent = host2.reconcile_webdav_pending_operation("absent-op")
            assert absent["state"] == "pending_missing"
            assert not any(m in _methods(state) for m in ("PUT", "MOVE"))
            assert (
                cs.ContinuityStore(tmp_path / "continuity-cred")
                .operation_detail("absent-op")["stage"]
                == "pending_result"
            )
            # Re-saving credentials for the same target cannot bypass the
            # old unresolved fact in its own scope.
            endpoint_now = ctx["store"].load()
            host2.save_webdav_config(
                url=endpoint_now.url,
                username=endpoint_now.username,
                password=endpoint_now.password,
            )
            endpoint_after = ctx["store"].load()
            new_scope = host2._webdav_check_scope(
                endpoint_after, ctx["store"]
            )
            assert new_scope[4] == target
            blocked_new = host2._unresolved_webdav_publish_operations_locked(
                new_scope
            )
            assert any(
                item["operation_id"] == "absent-op"
                for item in blocked_new
            )
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host2._assert_no_unresolved_webdav_publish_locked(
                    endpoint_after, ctx["store"]
                )
            assert caught.value.code == "WEBDAV_PUBLISH_PENDING"
            assert (
                cs.ContinuityStore(tmp_path / "continuity-cred")
                .operation_detail("absent-op")["stage"]
                == "pending_result"
            )
        finally:
            host2.retire()
        assert root_name


def test_cold_reopen_scheduled_reconcile_settles_plan_series_and_is_idempotent(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        schedule = bc.BackupSchedule(
            enabled=True,
            destination="webdav",
            interval_hours=6,
            encrypted=False,
            revision=1,
        )
        host.schedule_store.save(schedule)
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        assert wait_check(host)["classification"] == "safe_same_source"
        plan = host._run_schedule_tick(now=datetime.now(timezone.utc))
        assert plan is not None, host._schedule_last_plan
        scheduled = [
            op for op in host._ops.values()
            if op.get("_scheduled") and op.get("kind") == "backup"
        ]
        assert len(scheduled) == 1
        op_id = scheduled[0]["operation_id"]
        # Inject one original proof-ledger write failure in the worker.
        with patch.object(
            ledger,
            "record_upload_proof",
            side_effect=OSError("isolated scheduled proof fault"),
        ):
            finished = wait_op(host, op_id)
        assert finished["phase"] in ("completed", "error"), finished
        assert ledger.scope_facts(
            "webdav", *_target_config(host)
        )["coverage"]["k"] is None
        assert ledger.load()["plan_success"] is None
        assert host.schedule_store.load().last_success_name is None
        host.retire()
        ledger2 = cs.ContinuityStore(tmp_path / "continuity-cred")
        host2 = mh.MaintenanceHost(
            backup_service=ctx["backup"],
            restore_core=None,
            app_version="WD3-G2-03-test",
            source_identity={"fixture": "wd3-host"},
            webdav_store=ctx["store"],
            webdav_client_factory=ctx["factory"],
            webdav_work_root=tmp_path / "work-scheduled-reopen",
            schedule_store=bc.ScheduleStore(tmp_path / "schedule-cred"),
            continuity_store=ledger2,
        )
        try:
            state.requests.clear()
            reconciled = host2.reconcile_webdav_pending_operation(op_id)
            assert reconciled["state"] == "confirmed", reconciled
            detail = ledger2.operation_detail(op_id)
            target, config = _target_config(host2)
            facts = ledger2.scope_facts("webdav", target, config)
            assert facts["coverage"]["k"] == detail["n"]
            assert detail["descriptor_state"] == "complete"
            assert detail["relation_state"] == "complete"
            assert facts["base"]["snapshot_id"] == detail["frozen"]["snapshot_id"]
            assert (
                facts["inherited_point"]["snapshot_id"]
                == detail["frozen"]["snapshot_id"]
            )
            descriptors = list(state.root.joinpath("dav").glob("*.continuity.json"))
            assert len(descriptors) == 1
            assert not any(r["method"] == "MOVE" for r in state.requests)
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            assert any(
                r["method"] == "PUT" and r["path"].endswith(".continuity.json")
                for r in state.requests
            )
            assert any(
                r["method"] == "GET" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            loaded = host2.schedule_store.load()
            assert loaded.last_success_name == detail["frozen"]["target_name"]
            assert loaded.last_success_at is not None
            assert loaded.failure_count == 0
            ledger_plan = ledger2.load()["plan_success"]
            assert ledger_plan is not None
            assert ledger_plan["name"] == loaded.last_success_name
            assert ledger_plan["destination"] == "webdav"
            assert (
                host2._webdav_series_head(ctx["store"])
                == detail["frozen"]["target_name"]
            )
            first_at = loaded.last_success_at
            # Repeat explicit reconcile is idempotent and does not refresh plan.
            assert (
                host2.reconcile_webdav_pending_operation(op_id)["state"]
                == "resolved"
            )
            again = host2.schedule_store.load()
            assert again.last_success_at == first_at
            assert again.last_success_name == loaded.last_success_name
            assert ledger2.load()["plan_success"] == ledger_plan
        finally:
            host2.retire()


def test_reconcile_descriptor_failure_keeps_plan_and_package_then_completes_once(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        schedule = bc.BackupSchedule(
            enabled=True,
            destination="webdav",
            interval_hours=6,
            encrypted=False,
            revision=1,
        )
        host.schedule_store.save(schedule)
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.confirm_webdav_empty_target_root()
        assert wait_check(host)["classification"] == "safe_same_source"
        assert host._run_schedule_tick(now=datetime.now(timezone.utc)) is not None
        scheduled = [
            op for op in host._ops.values()
            if op.get("_scheduled") and op.get("kind") == "backup"
        ]
        op_id = scheduled[0]["operation_id"]
        with patch.object(
            ledger,
            "record_upload_proof",
            side_effect=OSError("scheduled proof write fault"),
        ):
            wait_op(host, op_id)
        host.retire()
        ledger2 = cs.ContinuityStore(tmp_path / "continuity-cred")
        host2 = mh.MaintenanceHost(
            backup_service=ctx["backup"],
            restore_core=None,
            app_version="WD3-G2-03-test",
            source_identity={"fixture": "wd3-host"},
            webdav_store=ctx["store"],
            webdav_client_factory=ctx["factory"],
            webdav_work_root=tmp_path / "work-desc-reopen",
            schedule_store=bc.ScheduleStore(tmp_path / "schedule-cred"),
            continuity_store=ledger2,
        )
        try:
            with patch.object(
                wb.WebdavClient,
                "publish_descriptor",
                side_effect=wb.WebdavError(
                    "WEBDAV_DESCRIPTOR_FAILED", "synthetic descriptor 503"
                ),
            ):
                first = host2.reconcile_webdav_pending_operation(op_id)
            assert first["state"] != "confirmed", first
            detail = ledger2.operation_detail(op_id)
            target, config = _target_config(host2)
            facts = ledger2.scope_facts("webdav", target, config)
            assert facts["coverage"]["k"] == detail["n"]
            assert facts["base"] is None
            assert facts["inherited_point"] is None
            assert detail["descriptor_state"] == "failed"
            loaded = host2.schedule_store.load()
            assert loaded.last_success_name == detail["frozen"]["target_name"]
            assert loaded.last_success_at is not None
            plan = ledger2.load()["plan_success"]
            assert plan["name"] == loaded.last_success_name
            assert host2._webdav_series_head(ctx["store"]) == loaded.last_success_name
            assert not list(state.root.joinpath("dav").glob("*.continuity.json"))
            first_at = loaded.last_success_at
            state.requests.clear()
            second = host2.reconcile_webdav_pending_operation(op_id)
            assert second["state"] == "confirmed", second
            again = host2.schedule_store.load()
            assert again.last_success_at == first_at
            assert again.last_success_name == loaded.last_success_name
            assert ledger2.load()["plan_success"] == plan
            assert len(list(state.root.joinpath("dav").glob("*.continuity.json"))) == 1
            assert not any(
                r["method"] == "MOVE" for r in state.requests
            )
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            facts = ledger2.scope_facts("webdav", target, config)
            assert facts["base"]["snapshot_id"] == detail["frozen"]["snapshot_id"]
            assert (
                facts["inherited_point"]["snapshot_id"]
                == detail["frozen"]["snapshot_id"]
            )
        finally:
            host2.retire()


def test_reconcile_does_not_retire_or_disturb_in_flight_original(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        target, config = _target_config(host)
        ledger.begin_operation(
            "intent-live",
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="manual",
        )
        ledger.freeze_operation(
            "intent-live",
            snapshot_id="a" * 32,
            n=1,
            package_sha256="b" * 64,
            package_size=10,
            target_name="kgm-backup-20261231T120000Z-" + "a" * 32 + ".kgmbackup",
            lineage_id=ledger.load()["profile_id"],
        )
        state.requests.clear()
        result = host.reconcile_webdav_pending_operation("intent-live")
        assert result["state"] == "pending_in_flight"
        detail = ledger.operation_detail("intent-live")
        assert detail["stage"] == "frozen"
        assert detail["possibly_sent"] is False
        assert state.requests == []
        with host._lock:
            active = host._new_op(
                "active-req", "backup", "uploading", "fp-active"
            )
        active_id = active["operation_id"]
        ledger.begin_operation(
            active_id,
            kind="backup",
            category="webdav",
            target=target,
            config_generation=config,
            trigger="manual",
        )
        ledger.freeze_operation(
            active_id,
            snapshot_id="c" * 32,
            n=2,
            package_sha256="d" * 64,
            package_size=10,
            target_name="kgm-backup-20261231T120000Z-" + "c" * 32 + ".kgmbackup",
            lineage_id=ledger.load()["profile_id"],
        )
        ledger.mark_uploading(
            active_id,
            package_sha256="d" * 64,
            package_size=10,
            target_name="kgm-backup-20261231T120000Z-" + "c" * 32 + ".kgmbackup",
        )
        state.requests.clear()
        result = host.reconcile_webdav_pending_operation(active_id)
        assert result["state"] == "pending_in_flight"
        detail = ledger.operation_detail(active_id)
        assert detail["stage"] == "uploading"
        assert detail["possibly_sent"] is True
        assert state.requests == []


def _seed_root_descriptor_503(ctx, request_id="r5-root"):
    state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
    host.grant_webdav_continuity_consent()
    wait_check(host)
    host.confirm_webdav_empty_target_root()
    assert wait_check(host)["classification"] == "safe_same_source"
    with patch.object(
        wb.WebdavClient,
        "publish_descriptor",
        side_effect=wb.WebdavError(
            "WEBDAV_DESCRIPTOR_FAILED", "synthetic descriptor 503"
        ),
    ):
        op = wait_op(
            host,
            host.start_webdav_backup(
                request_id=request_id,
                password=None,
                explicit_plaintext=True,
            ),
        )
    assert op["phase"] == "completed", op
    assert op.get("_descriptor_state") == "failed"
    wait_check(host)
    target, config = _target_config(host)
    detail = ledger.operation_detail(op["operation_id"])
    facts = ledger.scope_facts("webdav", target, config)
    assert detail["package_verified"] is True
    assert detail["descriptor_state"] == "failed"
    assert cs.is_operation_unresolved(detail) is True
    assert facts["coverage"]["k"] == detail["n"]
    assert len(facts["verified_packages"]) == 1
    assert facts["base"] is None
    assert facts["inherited_point"] is None
    assert not list(state.root.joinpath("dav").glob("*.continuity.json"))
    return op["operation_id"], target, config, detail["n"]


def _reopen_host(ctx, tmp_path, name="reopen"):
    return mh.MaintenanceHost(
        backup_service=ctx["backup"],
        restore_core=None,
        app_version="WD3-G2-03-test",
        source_identity={"fixture": "wd3-host"},
        webdav_store=ctx["store"],
        webdav_client_factory=ctx["factory"],
        webdav_work_root=tmp_path / f"work-{name}",
        schedule_store=bc.ScheduleStore(tmp_path / f"schedule-{name}"),
        continuity_store=cs.ContinuityStore(tmp_path / "continuity-cred"),
    )


def _assert_old_descriptor_unresolved(host, op_id, old_target, old_config, old_n):
    ledger = host.continuity_store
    detail = ledger.operation_detail(op_id)
    assert detail["descriptor_state"] != "complete"
    assert detail["relation_state"] != "complete"
    assert cs.is_operation_unresolved(detail) is True
    old_facts = ledger.scope_facts("webdav", old_target, old_config)
    assert old_facts["coverage"]["k"] == old_n
    assert len(old_facts["verified_packages"]) == 1
    assert old_facts["base"] is None
    assert old_facts["inherited_point"] is None


def test_r5_new_config_without_new_consent_cannot_reconcile_old_scope(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host = ctx["state"], ctx["host"]
        op_id, old_target, old_config, old_n = _seed_root_descriptor_503(ctx)
        host.retire()
        host2 = _reopen_host(ctx, tmp_path, "r5a")
        try:
            host2.start_startup_check()
            wait_check(host2)
            endpoint = ctx["store"].load()
            host2.save_webdav_config(
                url=endpoint.url,
                username=endpoint.username,
                password=endpoint.password,
            )
            assert host2.webdav_continuity_status()["consented"] is False
            new_target, new_config = _target_config(host2)
            assert new_target == old_target
            assert new_config != old_config
            wait_check(host2)
            state.requests.clear()
            result = host2.reconcile_webdav_pending_operation(op_id)
            assert result["state"] != "confirmed", result
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".continuity.json")
                for r in state.requests
            )
            assert not any(
                r["method"] == "GET" and r["path"].endswith(".continuity.json")
                for r in state.requests
            )
            assert not any(
                r["method"] == "GET" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            _assert_old_descriptor_unresolved(
                host2, op_id, old_target, old_config, old_n
            )
            new_facts = host2.continuity_store.scope_facts(
                "webdav", new_target, new_config
            )
            assert new_facts["base"] is None
            assert new_facts["coverage"]["k"] is None
            assert host2.continuity_store.load()["plan_success"] is None
            pending = host2._unresolved_webdav_publish_operations_locked(
                host2._webdav_check_scope(endpoint, ctx["store"])
            )
            assert any(item["operation_id"] == op_id for item in pending)
        finally:
            host2.retire()


def test_r5_new_consent_still_cannot_write_old_config_scope(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host = ctx["state"], ctx["host"]
        op_id, old_target, old_config, old_n = _seed_root_descriptor_503(ctx)
        host.retire()
        host2 = _reopen_host(ctx, tmp_path, "r5b")
        try:
            host2.start_startup_check()
            wait_check(host2)
            endpoint = ctx["store"].load()
            host2.save_webdav_config(
                url=endpoint.url,
                username=endpoint.username,
                password=endpoint.password,
            )
            new_target, new_config = _target_config(host2)
            assert new_target == old_target and new_config != old_config
            host2.grant_webdav_continuity_consent()
            assert host2.webdav_continuity_status()["consented"] is True
            wait_check(host2)
            state.requests.clear()
            result = host2.reconcile_webdav_pending_operation(op_id)
            assert result["state"] != "confirmed", result
            assert state.requests == []
            _assert_old_descriptor_unresolved(
                host2, op_id, old_target, old_config, old_n
            )
            new_facts = host2.continuity_store.scope_facts(
                "webdav", new_target, new_config
            )
            assert new_facts["base"] is None
            assert new_facts["coverage"]["k"] is None
            assert host2.continuity_store.load()["plan_success"] is None
            pending = host2._unresolved_webdav_publish_operations_locked(
                host2._webdav_check_scope(endpoint, ctx["store"])
            )
            assert any(item["operation_id"] == op_id for item in pending)
        finally:
            host2.retire()


def test_r5_config_switch_during_paused_reconcile_get_blocks_descriptor_write(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host = ctx["state"], ctx["host"]
        op_id, old_target, old_config, old_n = _seed_root_descriptor_503(ctx)
        host.retire()
        host2 = _reopen_host(ctx, tmp_path, "r5c")
        try:
            entered = threading.Event()
            release = threading.Event()
            gate = {"enabled": True}
            original_probe = wb.WebdavClient._probe_final

            def gated_probe(self, name, *, cancel=None):
                result = original_probe(self, name, cancel=cancel)
                if (
                    gate["enabled"]
                    and isinstance(name, str)
                    and name.endswith(".kgmbackup")
                ):
                    entered.set()
                    assert release.wait(15.0)
                return result

            result_box: dict = {}

            def run_reconcile():
                try:
                    result_box["result"] = host2.reconcile_webdav_pending_operation(
                        op_id
                    )
                except Exception as exc:  # noqa: BLE001
                    result_box["exc"] = exc

            state.requests.clear()
            with patch.object(
                wb.WebdavClient, "_probe_final", gated_probe
            ):
                worker = threading.Thread(target=run_reconcile)
                worker.start()
                assert entered.wait(15.0)
                endpoint = ctx["store"].load()
                host2.save_webdav_config(
                    url=endpoint.url,
                    username=endpoint.username,
                    password=endpoint.password,
                )
                assert host2.webdav_continuity_status()["consented"] is False
                before_release = len(state.requests)
                release.set()
                worker.join(20.0)
                assert not worker.is_alive()
                gate["enabled"] = False
            assert "exc" not in result_box, result_box
            result = result_box["result"]
            assert result["state"] != "confirmed", result
            after = state.requests[before_release:]
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".continuity.json")
                for r in state.requests
            )
            assert not any(
                r["method"] == "GET"
                and r["path"].endswith(".continuity.json")
                for r in after
            )
            _assert_old_descriptor_unresolved(
                host2, op_id, old_target, old_config, old_n
            )
            new_target, new_config = _target_config(host2)
            assert new_target == old_target and new_config != old_config
            new_facts = host2.continuity_store.scope_facts(
                "webdav", new_target, new_config
            )
            assert new_facts["base"] is None
            assert new_facts["coverage"]["k"] is None
            assert host2.continuity_store.load()["plan_success"] is None
        finally:
            release.set()
            host2.retire()


def test_r5_same_scope_cold_reopen_reconcile_still_restores_one_descriptor(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host = ctx["state"], ctx["host"]
        op_id, target, config, n = _seed_root_descriptor_503(ctx)
        host.retire()
        host2 = _reopen_host(ctx, tmp_path, "r5ok")
        try:
            state.requests.clear()
            result = host2.reconcile_webdav_pending_operation(op_id)
            assert result["state"] == "confirmed", result
            descriptor_puts = [
                r
                for r in state.requests
                if r["method"] == "PUT" and r["path"].endswith(".continuity.json")
            ]
            assert len(descriptor_puts) == 1
            assert not any(r["method"] == "MOVE" for r in state.requests)
            assert not any(
                r["method"] == "PUT" and r["path"].endswith(".kgmbackup")
                for r in state.requests
            )
            detail = host2.continuity_store.operation_detail(op_id)
            assert detail["descriptor_state"] == "complete"
            assert detail["relation_state"] == "complete"
            assert cs.is_operation_unresolved(detail) is False
            facts = host2.continuity_store.scope_facts("webdav", target, config)
            assert facts["coverage"]["k"] == n
            assert facts["base"]["snapshot_id"] == detail["frozen"]["snapshot_id"]
            assert (
                facts["inherited_point"]["snapshot_id"]
                == detail["frozen"]["snapshot_id"]
            )
            assert len(list(state.root.joinpath("dav").glob("*.continuity.json"))) == 1
        finally:
            host2.retire()
