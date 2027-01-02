"""WD5 G2 host/bridge continuation and restore-invalidation tests (synthetic)."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

import continuity_actions
import maintenance_host as mh
from test_wd3_host import (
    _target_config,
    create_package,
    edit_local,
    publish_root,
    real_host,
    wait_check,
    wait_op,
)
from test_wd3_webdav import collection
from test_wd4_bridge import _make_api, _rebind


def _profile_name(ctx) -> str:
    connection = sqlite3.connect(str(ctx["runtime"].db_path), timeout=10)
    try:
        row = connection.execute("SELECT display_name FROM local_profile").fetchone()
        return str(row[0])
    finally:
        connection.close()


def _set_local_profile(ctx, name: str, change_seq: int) -> None:
    connection = sqlite3.connect(str(ctx["runtime"].db_path), timeout=10)
    try:
        connection.execute(
            "UPDATE local_profile SET display_name = ?", (name,)
        )
        if change_seq == 0:
            connection.execute(
                "UPDATE local_continuity_state SET change_seq = 0, "
                "last_change_at = NULL, changed_modules_json = NULL"
            )
        else:
            connection.execute(
                "UPDATE local_continuity_state SET change_seq = ?",
                (change_seq,),
            )
        connection.commit()
    finally:
        connection.close()


def _upload_package(ctx, path: Path, snapshot, *, descriptor: bool = True):
    client = ctx["factory"](ctx["store"].load())
    created_at = str(snapshot.manifest["created_at"])
    uploaded = client.upload(
        path,
        snapshot.snapshot_id,
        created_at=created_at,
        cancel=threading.Event(),
    )
    assert uploaded.verified is True and uploaded.name == uploaded.proof_name
    if descriptor:
        target, config = _target_config(ctx["host"])
        facts = ctx["ledger"].scope_facts("webdav", target, config)
        alias_obj = facts.get("device_alias")
        alias = (
            alias_obj.get("alias")
            if isinstance(alias_obj, dict) and alias_obj.get("alias")
            else "dev_manualdevice123456"
        )
        spec = snapshot.snapshot_source
        source = {"state": spec.state}
        if spec.state == "parent":
            source["parent_snapshot_id"] = spec.parent_snapshot_id
            source["parent_package_sha256"] = spec.parent_package_sha256
        raw = continuity_actions.descriptor_for_snapshot(
            snapshot_id=snapshot.snapshot_id,
            family_id=snapshot.lineage_id,
            device_id=alias,
            created_at=created_at,
            package_name=uploaded.name,
            package_bytes=int(snapshot.size),
            package_sha256=snapshot.sha256,
            source=source,
        )
        client.publish_descriptor(
            uploaded.name, raw, cancel=threading.Event()
        )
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


def _manual_preview(ctx, *, name: str, request_id: str = "manual"):
    host = ctx["host"]
    endpoint = host.webdav_store.load()
    ref = host.start_webdav_download(
        request_id=f"{request_id}-download",
        version_name=name,
        endpoint_fingerprint=host._endpoint_fingerprint(endpoint),
    )
    downloaded = wait_op(host, ref)
    assert downloaded["phase"] == "downloaded", downloaded
    selection_id = downloaded["selection"]["selection_id"]
    verify_ref = host.start_restore_verify(
        request_id=f"{request_id}-verify",
        selection_id=selection_id,
        password=None,
    )
    preview = wait_op(host, verify_ref)
    assert preview["phase"] == "preview", preview
    return selection_id, verify_ref, preview


def _wait_host_phase(host, ref, phases, timeout=30.0):
    import time

    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        result = host.query({"request_id": ref["request_id"]})
        if result.get("state") == "found":
            last = result["status"]
            if last["phase"] in phases:
                return last
        time.sleep(0.02)
    raise AssertionError(f"phase {phases} not reached: {last}")


def _with_prepare_spy(ctx):
    calls: list[dict] = []
    original = ctx["restore_core"].prepare

    def spy(preview, *, cancel, progress):
        calls.append({"preview": preview})
        return original(preview, cancel=cancel, progress=progress)

    return calls, patch.object(ctx["restore_core"], "prepare", side_effect=spy)


@pytest.mark.parametrize(
    "mutation",
    ["local_save", "unsaved", "third_point", "same_name_replaced", "target_switch"],
)
def test_manual_webdav_preview_invalidates_before_prepare(tmp_path, mutation):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "manual-root")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=True)
        before_name = _profile_name(ctx)
        selection_id, ref, preview = _manual_preview(
            ctx, name=uploaded["name"], request_id=f"m-{mutation}"
        )
        token = preview["preview"]["preview_id"]
        if mutation == "local_save":
            edit_local(ctx, "预览后再次保存")
        elif mutation == "unsaved":
            host.set_continuity_unsaved_input(True)
        elif mutation == "third_point":
            third_path, third_snapshot = create_package(ctx, "manual-third")
            _upload_package(ctx, third_path, third_snapshot, descriptor=False)
        elif mutation == "same_name_replaced":
            remote_root = collection(state) / uploaded["name"]
            with remote_root.open("r+b") as handle:
                handle.seek(40)
                raw = handle.read(1)
                handle.seek(40)
                handle.write(bytes([raw[0] ^ 0xFF]))
        elif mutation == "target_switch":
            endpoint = ctx["store"].load()
            ctx["store"].save(
                url=f"https://127.0.0.1:{ctx['port']}/other/",
                username=endpoint.username,
                password=endpoint.password,
            )
        state.requests.clear()
        calls, spy = _with_prepare_spy(ctx)
        with spy:
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host.confirm_restore(
                    request_id=f"m-{mutation}-confirm",
                    operation_id=ref["operation_id"],
                    generation=ref["generation"],
                    confirmation_token=token,
                )
        assert calls == [], f"prepare ran for {mutation}: {caught.value.code}"
        if mutation == "unsaved":
            assert caught.value.code == "CONTINUITY_UNSAVED_INPUT"
        elif mutation == "target_switch":
            assert caught.value.code in {
                "WEBDAV_ENDPOINT_CHANGED",
                "WEBDAV_SCOPE_CHANGED",
                "CONTINUITY_CHOICE_STALE",
                "RESTORE_PREVIEW_STALE",
            }
        else:
            assert caught.value.code in {
                "RESTORE_PREVIEW_STALE",
                "CONTINUITY_CHOICE_STALE",
            }
        expected_name = (
            "预览后再次保存" if mutation == "local_save" else before_name
        )
        assert _profile_name(ctx) == expected_name
        assert ctx["ledger"].load().get("restore") is None
        assert not any(
            request["method"] == "GET"
            and str(request["path"]).endswith(".continuity.json")
            for request in state.requests
        )
        assert selection_id


def test_manual_webdav_requires_full_version_set_and_selected_original_bytes(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "manual-root")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=True)
        state.requests.clear()
        selection_id, ref, preview = _manual_preview(
            ctx, name=uploaded["name"], request_id="manual-ok"
        )
        assert any(r["method"] == "PROPFIND" for r in state.requests)
        assert not any(
            r["method"] == "GET"
            and r["path"].endswith(".continuity.json")
            for r in state.requests
        )
        state.requests.clear()
        confirm_ref = host.confirm_restore(
            request_id="manual-ok-confirm",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token=preview["preview"]["preview_id"],
        )
        done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "completed", done
        assert any(
            r["method"] == "GET" and r["path"].endswith(".kgmbackup")
            for r in state.requests
        )
        assert not any(
            r["method"] == "GET"
            and r["path"].endswith(".continuity.json")
            for r in state.requests
        )
        target, config = _target_config(host)
        facts = ctx["ledger"].scope_facts("webdav", target, config)
        assert facts["base"] is None
        assert facts["manual_origin"]["snapshot_id"] == snapshot.snapshot_id
        assert selection_id


@pytest.mark.parametrize("race", ["local_save", "unsaved"])
def test_exclusive_barrier_rechecks_local_binding_before_protection(tmp_path, race):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "manual-root")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        before_name = _profile_name(ctx)
        _selection_id, ref, preview = _manual_preview(
            ctx, name=uploaded["name"], request_id=f"race-{race}"
        )
        original_prepare = ctx["restore_core"].prepare
        protection_calls: list[str] = []
        from app.local.backup_snapshot import SnapshotService

        original_capture = SnapshotService.capture_maintenance_protection

        def capture_spy(self, *args, **kwargs):
            protection_calls.append("capture")
            return original_capture(self, *args, **kwargs)

        def prepare_then_race(preview_obj, *, cancel, progress):
            prepared = original_prepare(preview_obj, cancel=cancel, progress=progress)
            if race == "local_save":
                edit_local(ctx, "独占前又保存")
            else:
                host.set_continuity_unsaved_input(True)
            return prepared

        with patch.object(
            ctx["restore_core"], "prepare", side_effect=prepare_then_race
        ), patch.object(
            SnapshotService, "capture_maintenance_protection", capture_spy
        ):
            confirm_ref = host.confirm_restore(
                request_id=f"race-{race}-confirm",
                operation_id=ref["operation_id"],
                generation=ref["generation"],
                confirmation_token=preview["preview"]["preview_id"],
            )
            done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "error", done
        assert done["error"]["code"] in {
            "RESTORE_PREVIEW_STALE",
            "CONTINUITY_CHOICE_STALE",
            "CONTINUITY_UNSAVED_INPUT",
        }
        assert protection_calls == []
        expected_name = (
            "独占前又保存" if race == "local_save" else before_name
        )
        assert _profile_name(ctx) == expected_name
        assert ctx["ledger"].load().get("restore") is None
        assert not list(Path(ctx["runtime"].data_dir).parent.rglob("pre-restore.kgmbackup"))


def _seed_remote_successor(ctx, *, password: str | None = None):
    host, state, ledger = ctx["host"], ctx["state"], ctx["ledger"]
    publish_root(host, state)
    target, config = _target_config(host)
    facts = ledger.scope_facts("webdav", target, config)
    base = facts["base"]
    original_name = _profile_name(ctx)
    if password is None:
        edit_local(ctx, "另一台电脑的新版本")
        path, snapshot = create_package(ctx, "successor", parent=base)
    else:
        edit_local(ctx, "另一台电脑的新版本")
        path = Path(ctx["tmp_path"]) / "successor-encrypted.kgmbackup"
        from app.local import continuity as continuity_state

        snapshot = ctx["backup"].create(
            path,
            password=password,
            cancel=threading.Event(),
            snapshot_source=continuity_state.SnapshotSourceSpec(
                state="parent",
                parent_snapshot_id=base["snapshot_id"],
                parent_package_sha256=base["package_sha256"],
            ),
        )
    uploaded = _upload_package(ctx, path, snapshot, descriptor=True)
    _set_local_profile(ctx, original_name, int(base["change_seq"]))
    host._sync_continuity_identity()
    host.start_backup_workbench_check()
    wait_check(host)
    return base, uploaded


def _status_external_binding(api, ctx):
    status = api.get_backup_workbench_status()
    assert status["main_status"] == "external_clue", status
    action = status["actions"]["verify_remote"]
    assert action["available"] is True and action["binding"], status
    return status, action["binding"]


def test_successor_from_external_clue_verify_continue_preview_confirm(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        base, uploaded = _seed_remote_successor(ctx)
        api, ticket = _make_api(ctx)
        state.requests.clear()
        status, binding = _status_external_binding(api, ctx)
        assert "verify_remote" in status["actions"]
        verified = api.verify_backup_workbench_remote({"binding": binding})
        assert verified["ok"] is True, verified
        assert verified["verified"] is True, verified
        assert verified["state"] == "successor", verified
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        after = api.get_backup_workbench_status()
        assert after["main_status"] == "remote_successor", after
        cont = after["actions"]["continue_work"]
        assert cont["available"] is True and cont["binding"]
        started = api.start_backup_workbench_continuation(
            {"binding": cont["binding"]}
        )
        assert started["ok"] is True, started
        download = wait_op(host, started)
        assert download["phase"] == "downloaded", download
        selection_id = download["selection"]["selection_id"]
        assert _profile_name(ctx) == "WD3 宿主教师"
        target, config = _target_config(host)
        old_facts = ledger.scope_facts("webdav", target, config)
        assert old_facts["base"]["snapshot_id"] == base["snapshot_id"]
        assert old_facts["last_adoption"] is None
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        verify_ref = api.start_restore_verify(
            {
                "request_id": "succ-verify",
                "selection_id": selection_id,
                "password": None,
            }
        )
        preview_op = wait_op(host, verify_ref)
        assert preview_op["phase"] == "preview", preview_op
        confirm_ref = api.confirm_restore(
            {
                "request_id": "succ-confirm",
                "operation_id": verify_ref["operation_id"],
                "generation": verify_ref["generation"],
                "confirmation_token": preview_op["preview"]["preview_id"],
            }
        )
        done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "completed", done
        assert _profile_name(ctx) == "另一台电脑的新版本"
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        new_facts = ledger.scope_facts("webdav", target, config)
        assert new_facts["base"]["snapshot_id"] == uploaded["point"]["snapshot_id"]
        assert new_facts["base"]["package_sha256"] == uploaded["sha256"]
        assert new_facts["last_adoption"] is not None
        raw = ledger.load()
        assert raw["last_restore_completed"]["trusted_adoption"] is True
        assert raw["restore"] is None
        state.requests.clear()
        edit_local(ctx, "恢复后首笔编辑")
        host._sync_continuity_identity()
        after_edit = api.get_backup_workbench_status()
        assert after_edit["has_unuploaded_changes"] is True
        assert after_edit["local_change_seq"] == 2
        assert after_edit["covered_change_seq"] == 1
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )


def test_successor_wrong_password_verify_retry_then_valid_selection_retry(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        base, _uploaded = _seed_remote_successor(ctx, password="right-pass")
        api, _ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        wrong = api.verify_backup_workbench_remote(
            {"binding": binding, "password": "wrong-pass"}
        )
        assert wrong["ok"] is True, wrong
        assert wrong["verified"] is False
        assert wrong["state"] == "password_required"
        assert api.get_backup_workbench_status()["main_status"] == "external_clue"
        _status2, binding2 = _status_external_binding(api, ctx)
        right = api.verify_backup_workbench_remote(
            {"binding": binding2, "password": "right-pass"}
        )
        assert right["ok"] is True and right["verified"] is True, right
        assert right["state"] == "successor"
        after = api.get_backup_workbench_status()
        assert after["main_status"] == "remote_successor"
        started = api.start_backup_workbench_continuation(
            {"binding": after["actions"]["continue_work"]["binding"]}
        )
        assert started["ok"] is True
        download = wait_op(host, started)
        assert download["phase"] == "downloaded"
        selection_id = download["selection"]["selection_id"]
        wrong_verify = api.start_restore_verify(
            {
                "request_id": "succ-wrong-pw",
                "selection_id": selection_id,
                "password": "wrong-pass",
            }
        )
        wrong_op = _wait_host_phase(host, wrong_verify, {"password", "error"})
        assert wrong_op["phase"] == "password"
        assert wrong_op["error"]["code"] == "WRONG_PASSWORD"
        edit_local(ctx, "口令错后保存")
        host._sync_continuity_identity()
        stale = api.start_restore_verify(
            {
                "request_id": "succ-stale-retry",
                "selection_id": selection_id,
                "password": "right-pass",
            }
        )
        assert stale.get("ok") is not True
        assert stale["error"]["code"] in {
            "CONTINUITY_CHOICE_STALE",
            "CONTINUITY_SCOPE_CHANGED",
            "WEBDAV_SCOPE_CHANGED",
        }
        _set_local_profile(ctx, "WD3 宿主教师", int(base["change_seq"]))
        host._sync_continuity_identity()
        status2 = api.get_backup_workbench_status()
        assert status2["main_status"] == "remote_successor", status2
        started2 = api.start_backup_workbench_continuation(
            {"binding": status2["actions"]["continue_work"]["binding"]}
        )
        assert started2["ok"] is True, started2
        download2 = wait_op(host, started2)
        assert download2["phase"] == "downloaded"
        sel2 = download2["selection"]["selection_id"]
        bad2 = api.start_restore_verify(
            {
                "request_id": "succ-wrong-pw-2",
                "selection_id": sel2,
                "password": "wrong-pass",
            }
        )
        assert _wait_host_phase(host, bad2, {"password", "error"})["phase"] == "password"
        good2 = api.start_restore_verify(
            {
                "request_id": "succ-good-pw",
                "selection_id": sel2,
                "password": "right-pass",
            }
        )
        preview = wait_op(host, good2)
        assert preview["phase"] == "preview", preview


def test_successor_binding_invalidates_on_old_page_third_point_and_same_name(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        base, uploaded = _seed_remote_successor(ctx)
        api, ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
        after = api.get_backup_workbench_status()
        cont_binding = after["actions"]["continue_work"]["binding"]
        _rebind(api)
        old = api.start_backup_workbench_continuation({"binding": cont_binding})
        assert old["ok"] is False
        assert old["error"]["code"] in {
            "WORKBENCH_CONFIRMATION_INVALID",
            "INVALID_PAGE_BINDING",
            "BRIDGE_NOT_READY",
        }
        fresh = api.get_backup_workbench_status()
        cont_binding2 = fresh["actions"]["continue_work"]["binding"]
        third_path, third_snapshot = create_package(ctx, "succ-third", parent=base)
        third_uploaded = _upload_package(ctx, third_path, third_snapshot, descriptor=True)
        stale = api.start_backup_workbench_continuation({"binding": cont_binding2})
        assert stale["ok"] is False
        assert stale["error"]["code"] in {
            "WORKBENCH_CONFIRMATION_INVALID",
            "CONTINUITY_CHOICE_STALE",
            "WORKBENCH_ACTION_FAILED",
        }
        (collection(state) / third_uploaded["name"]).unlink()
        (collection(state) / (third_uploaded["name"] + ".continuity.json")).unlink()
        host.start_backup_workbench_check()
        wait_check(host)
        status = api.get_backup_workbench_status()
        if status["actions"]["verify_remote"]["available"]:
            res = api.verify_backup_workbench_remote(
                {"binding": status["actions"]["verify_remote"]["binding"]}
            )
            assert res["verified"] is True, res
        status = api.get_backup_workbench_status()
        assert status["main_status"] == "remote_successor", status
        started = api.start_backup_workbench_continuation(
            {"binding": status["actions"]["continue_work"]["binding"]}
        )
        assert started["ok"] is True, started
        download = wait_op(host, started)
        assert download["phase"] == "downloaded"
        selection_id = download["selection"]["selection_id"]
        verify_ref = api.start_restore_verify(
            {
                "request_id": "succ-verify-before-replace",
                "selection_id": selection_id,
                "password": None,
            }
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        remote = collection(state) / uploaded["name"]
        with remote.open("r+b") as handle:
            handle.seek(40)
            saved = handle.read(1)
            handle.seek(40)
            handle.write(bytes([saved[0] ^ 0xFF]))
        calls, spy = _with_prepare_spy(ctx)
        with spy:
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host.confirm_restore(
                    request_id="succ-confirm-replaced",
                    operation_id=verify_ref["operation_id"],
                    generation=verify_ref["generation"],
                    confirmation_token=preview["preview"]["preview_id"],
                )
        assert calls == []
        assert caught.value.code in {
            "CONTINUITY_CHOICE_STALE",
            "RESTORE_PREVIEW_STALE",
        }
        target, config = _target_config(host)
        facts = ctx["ledger"].scope_facts("webdav", target, config)
        assert facts["choice"]["invalidated"] is True


def test_successor_double_click_starts_one_download(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        _seed_remote_successor(ctx)
        api, _ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
        after = api.get_backup_workbench_status()
        cont = after["actions"]["continue_work"]["binding"]
        before = {op["operation_id"] for op in host._ops.values()}
        barrier = threading.Barrier(2)
        results: list[dict] = []

        def call_once():
            barrier.wait(5.0)
            results.append(
                api.start_backup_workbench_continuation({"binding": cont})
            )

        threads = [threading.Thread(target=call_once) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10.0)
            assert not thread.is_alive()
        assert sum(1 for item in results if item.get("ok") is True) == 1
        failures = [item for item in results if item.get("ok") is not True]
        assert failures and failures[0]["error"]["code"] == (
            "WORKBENCH_CONFIRMATION_INVALID"
        )
        new_ops = [
            op for op in host._ops.values() if op["operation_id"] not in before
        ]
        assert len(new_ops) == 1
        assert new_ops[0]["kind"] == "restore"
        wait_op(host, new_ops[0], timeout=20.0)


def test_original_group_protection_is_after_exclusive_before_transport_stop(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "manual-root")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        _selection_id, ref, preview = _manual_preview(
            ctx, name=uploaded["name"], request_id="order"
        )
        from app.local import backup_barrier

        events: list[str] = []

        class Hooks:
            def wait_host_idle(self, cancel):
                events.append("wait_idle")
                barrier = backup_barrier.get_barrier(ctx["runtime"].data_dir)
                assert barrier.exclusive_owner is not None
                files = list(
                    Path(ctx["runtime"].data_dir).parent.rglob("pre-restore.kgmbackup")
                )
                assert len(files) == 1 and files[0].stat().st_size > 0
                return True

            def stop_transport(self):
                events.append("stop_transport")
                barrier = backup_barrier.get_barrier(ctx["runtime"].data_dir)
                assert barrier.exclusive_owner is not None
                files = list(
                    Path(ctx["runtime"].data_dir).parent.rglob("pre-restore.kgmbackup")
                )
                assert len(files) == 1 and files[0].stat().st_size > 0
                return True

        host._base_hooks = Hooks()
        host.hooks.base = host._base_hooks
        confirm_ref = host.confirm_restore(
            request_id="order-confirm",
            operation_id=ref["operation_id"],
            generation=ref["generation"],
            confirmation_token=preview["preview"]["preview_id"],
        )
        done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "completed", done.get("error")
        assert events == ["wait_idle", "stop_transport"]


def test_protection_failure_never_overwrites_old_group(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "manual-root")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        before_name = _profile_name(ctx)
        _selection_id, ref, preview = _manual_preview(
            ctx, name=uploaded["name"], request_id="protect-fail"
        )
        from app.local.backup_snapshot import SnapshotService

        with patch.object(
            SnapshotService,
            "capture_maintenance_protection",
            side_effect=RuntimeError("synthetic disk full"),
        ):
            confirm_ref = host.confirm_restore(
                request_id="protect-fail-confirm",
                operation_id=ref["operation_id"],
                generation=ref["generation"],
                confirmation_token=preview["preview"]["preview_id"],
            )
            done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "error", done
        assert done["error"]["code"] == "RESTORE_PROTECTION_FAILED"
        assert _profile_name(ctx) == before_name
        assert ctx["ledger"].load().get("restore") is None
        assert not list(Path(ctx["runtime"].data_dir).parent.rglob("pre-restore.kgmbackup"))


def test_ledger_commit_failure_after_reopen_preserves_restored_data(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        _base, uploaded = _seed_remote_successor(ctx)
        api, _ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
        status = api.get_backup_workbench_status()
        started = api.start_backup_workbench_continuation(
            {"binding": status["actions"]["continue_work"]["binding"]}
        )
        download = wait_op(host, started)
        selection_id = download["selection"]["selection_id"]
        verify_ref = api.start_restore_verify(
            {"request_id": "ledger-v", "selection_id": selection_id, "password": None}
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview"
        state.requests.clear()

        def fail_commit(transition):
            raise OSError("synthetic ledger failure")

        with patch.object(ledger, "restore_committed", side_effect=fail_commit):
            confirm_ref = api.confirm_restore(
                {
                    "request_id": "ledger-c",
                    "operation_id": verify_ref["operation_id"],
                    "generation": verify_ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "error", done
        assert done["error"]["code"] in {
            "CONTINUITY_COMMIT_PENDING",
            "CONTINUITY_COMMIT_STALE",
        }
        assert _profile_name(ctx) == "另一台电脑的新版本"
        assert list(Path(ctx["runtime"].data_dir).parent.rglob("pre-restore.kgmbackup"))
        raw = ledger.load()
        assert raw["restore"] is not None
        assert raw["last_restore_completed"] is None
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        with pytest.raises(mh.MaintenanceHostError) as blocked:
            host.start_webdav_backup(
                request_id="after-ledger-fail",
                password=None,
                explicit_plaintext=True,
            )
        assert blocked.value.code in {
            "RECOVERY_REQUIRED",
            "CONTINUITY_RESTORE_PENDING",
        }
        assert uploaded


@pytest.mark.parametrize("mutation", ["local_save", "unsaved", "third_point"])
def test_successor_preview_invalidates_before_prepare(tmp_path, mutation):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        base, _uploaded = _seed_remote_successor(ctx)
        api, _ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
        status = api.get_backup_workbench_status()
        started = api.start_backup_workbench_continuation(
            {"binding": status["actions"]["continue_work"]["binding"]}
        )
        download = wait_op(host, started)
        selection_id = download["selection"]["selection_id"]
        verify_ref = api.start_restore_verify(
            {
                "request_id": f"succ-mut-{mutation}-v",
                "selection_id": selection_id,
                "password": None,
            }
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        if mutation == "local_save":
            edit_local(ctx, "后继预览后保存")
        elif mutation == "unsaved":
            host.set_continuity_unsaved_input(True)
        else:
            third_path, third_snapshot = create_package(
                ctx, "succ-preview-third", parent=base
            )
            _upload_package(
                ctx, third_path, third_snapshot, descriptor=True
            )
        calls, spy = _with_prepare_spy(ctx)
        with spy:
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host.confirm_restore(
                    request_id=f"succ-mut-{mutation}-c",
                    operation_id=verify_ref["operation_id"],
                    generation=verify_ref["generation"],
                    confirmation_token=preview["preview"]["preview_id"],
                )
        assert calls == []
        if mutation == "unsaved":
            assert caught.value.code == "CONTINUITY_UNSAVED_INPUT"
        else:
            assert caught.value.code == "CONTINUITY_CHOICE_STALE"
        target, config = _target_config(host)
        facts = ctx["ledger"].scope_facts("webdav", target, config)
        assert facts["choice"]["invalidated"] is True
        assert ctx["ledger"].load().get("restore") is None


def test_reopen_failure_keeps_installed_data_protection_and_pending_ledger(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        _seed_remote_successor(ctx)
        api, _ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
        status = api.get_backup_workbench_status()
        started = api.start_backup_workbench_continuation(
            {"binding": status["actions"]["continue_work"]["binding"]}
        )
        download = wait_op(host, started)
        selection_id = download["selection"]["selection_id"]
        verify_ref = api.start_restore_verify(
            {"request_id": "reopen-v", "selection_id": selection_id, "password": None}
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview"
        host.reopen_host = lambda: {"state": "reopen_failed"}
        state.requests.clear()
        confirm_ref = host.confirm_restore(
            request_id="reopen-c",
            operation_id=verify_ref["operation_id"],
            generation=verify_ref["generation"],
            confirmation_token=preview["preview"]["preview_id"],
        )
        done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "error", done
        assert done["error"]["code"] == "REOPEN_FAILED"
        assert done["error"]["committed"] is True
        assert _profile_name(ctx) == "另一台电脑的新版本"
        assert list(Path(ctx["runtime"].data_dir).parent.rglob("pre-restore.kgmbackup"))
        raw = ledger.load()
        assert raw["restore"] is not None
        assert raw["last_restore_completed"] is None
        assert host.recovery_required() is True
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        with pytest.raises(mh.MaintenanceHostError) as blocked:
            host.start_webdav_backup(
                request_id="after-reopen-fail",
                password=None,
                explicit_plaintext=True,
            )
        assert blocked.value.code == "RECOVERY_REQUIRED"


@pytest.mark.parametrize(
    "mutation", ["local_save", "unsaved", "target_switch", "same_name"]
)
def test_continuation_binding_invalidates_before_click(tmp_path, mutation):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        _base, uploaded = _seed_remote_successor(ctx)
        api, _ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
        status = api.get_backup_workbench_status()
        cont_binding = status["actions"]["continue_work"]["binding"]
        if mutation == "local_save":
            edit_local(ctx, "点击前保存")
        elif mutation == "unsaved":
            host.set_continuity_unsaved_input(True)
        elif mutation == "target_switch":
            endpoint = ctx["store"].load()
            ctx["store"].save(
                url=f"https://127.0.0.1:{ctx['port']}/other/",
                username=endpoint.username,
                password=endpoint.password,
            )
        else:
            remote = collection(state) / uploaded["name"]
            with remote.open("r+b") as handle:
                handle.seek(40)
                saved = handle.read(1)
                handle.seek(40)
                handle.write(bytes([saved[0] ^ 0xFF]))
        before = {op["operation_id"] for op in host._ops.values()}
        state.requests.clear()
        result = api.start_backup_workbench_continuation(
            {"binding": cont_binding}
        )
        assert result["ok"] is False, result
        assert result["error"]["code"] in {
            "WORKBENCH_CONFIRMATION_INVALID",
            "CONTINUITY_CHOICE_STALE",
            "CONTINUITY_UNSAVED_INPUT",
            "WEBDAV_SCOPE_CHANGED",
            "WEBDAV_ENDPOINT_CHANGED",
        }
        assert {op["operation_id"] for op in host._ops.values()} == before
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        assert ctx["ledger"].load().get("restore") is None


# -- WD5 R1: page binding, final relist, anchor and non-revival ----------


def _manual_preview_via_api(ctx, api, name, request_id):
    host = ctx["host"]
    endpoint = host.webdav_store.load()
    ref = api.start_webdav_download(
        {
            "request_id": f"{request_id}-download",
            "version_name": name,
            "endpoint_fingerprint": host._endpoint_fingerprint(endpoint),
        }
    )
    downloaded = wait_op(host, ref)
    assert downloaded["phase"] == "downloaded", downloaded
    selection_id = downloaded["selection"]["selection_id"]
    verify_ref = api.start_restore_verify(
        {
            "request_id": f"{request_id}-verify",
            "selection_id": selection_id,
            "password": None,
        }
    )
    preview = wait_op(host, verify_ref)
    assert preview["phase"] == "preview", preview
    return selection_id, verify_ref, preview


def _successor_preview_via_api(ctx, api, request_id):
    host = ctx["host"]
    _seed_remote_successor(ctx)
    _status, binding = _status_external_binding(api, ctx)
    assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
    status = api.get_backup_workbench_status()
    started = api.start_backup_workbench_continuation(
        {"binding": status["actions"]["continue_work"]["binding"]}
    )
    downloaded = wait_op(host, started)
    assert downloaded["phase"] == "downloaded", downloaded
    selection_id = downloaded["selection"]["selection_id"]
    verify_ref = api.start_restore_verify(
        {
            "request_id": f"{request_id}-verify",
            "selection_id": selection_id,
            "password": None,
        }
    )
    preview = wait_op(host, verify_ref)
    assert preview["phase"] == "preview", preview
    return selection_id, verify_ref, preview


def _movement_spies():
    from app.local import restore_group

    moves: list[tuple] = []
    original = restore_group.move_live_component_to_old

    def move_spy(paths, name):
        moves.append((paths, name))
        return original(paths, name)

    return moves, patch.object(
        restore_group, "move_live_component_to_old", side_effect=move_spy
    )


@pytest.mark.parametrize("kind", ["manual", "successor"])
def test_rebound_page_cannot_confirm_old_preview_before_prepare(tmp_path, kind):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        api, _ticket = _make_api(ctx)
        if kind == "manual":
            pkg_path, snapshot = create_package(ctx, "r1-manual-page")
            uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
            _sel, ref, preview = _manual_preview_via_api(
                ctx, api, uploaded["name"], "r1-manual-page"
            )
        else:
            _sel, ref, preview = _successor_preview_via_api(
                ctx, api, "r1-succ-page"
            )
        _rebind(api)
        prepare_calls, prepare_spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with prepare_spy, move_spy:
            result = api.confirm_restore(
                {
                    "request_id": f"r1-{kind}-old-page-confirm",
                    "operation_id": ref["operation_id"],
                    "generation": ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                wait_op(host, result, timeout=30.0)
        assert isinstance(result, dict) and result.get("error"), result
        assert prepare_calls == [], "old page preview reached prepare"
        assert moves == [], "old page preview moved live files"
        assert ctx["ledger"].load().get("restore") is None


@pytest.mark.parametrize("kind", ["manual", "successor"])
def test_rebind_during_confirm_probe_rejects_before_prepare(tmp_path, kind):
    import continuity_host

    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        api, _ticket = _make_api(ctx)
        if kind == "manual":
            pkg_path, snapshot = create_package(ctx, "r1-probe-manual")
            uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
            _sel, ref, preview = _manual_preview_via_api(
                ctx, api, uploaded["name"], "r1-probe-manual"
            )
        else:
            _sel, ref, preview = _successor_preview_via_api(
                ctx, api, "r1-probe-succ"
            )
        original = continuity_host.verify_remote_object
        rebound = {"done": False}

        def probe_then_rebind(client, name, *, expected_size, expected_sha256):
            outcome = original(
                client,
                name,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
            )
            if not rebound["done"]:
                rebound["done"] = True
                _rebind(api)
            return outcome

        prepare_calls, prepare_spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with patch.object(
            continuity_host, "verify_remote_object", side_effect=probe_then_rebind
        ), prepare_spy, move_spy:
            result = api.confirm_restore(
                {
                    "request_id": f"r1-{kind}-inflight-confirm",
                    "operation_id": ref["operation_id"],
                    "generation": ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                wait_op(host, result, timeout=30.0)
        assert rebound["done"] is True
        assert isinstance(result, dict) and result.get("error"), result
        assert prepare_calls == [], "rebound in-flight confirm reached prepare"
        assert moves == []


def test_rebind_during_verify_api_action_is_rejected(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        _seed_remote_successor(ctx)
        api, _ticket = _make_api(ctx)
        _status, binding = _status_external_binding(api, ctx)
        original = ctx["host"]._verify_remote_packages
        rebound = {"done": False}

        def verify_then_rebind(*args, **kwargs):
            result = original(*args, **kwargs)
            if not rebound["done"]:
                rebound["done"] = True
                _rebind(api)
            return result

        with patch.object(
            ctx["host"], "_verify_remote_packages", side_effect=verify_then_rebind
        ):
            result = api.verify_backup_workbench_remote({"binding": binding})
        assert rebound["done"] is True
        assert result.get("ok") is not True or result.get("error"), result


def test_rebind_during_prepare_blocks_before_move_and_protection(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        api, _ticket = _make_api(ctx)
        _sel, ref, preview = _successor_preview_via_api(ctx, api, "r1-prep")
        original_prepare = ctx["restore_core"].prepare

        def prepare_then_rebind(preview_obj, *, cancel, progress):
            prepared = original_prepare(preview_obj, cancel=cancel, progress=progress)
            _rebind(api)
            return prepared

        moves, move_spy = _movement_spies()
        from app.local.backup_snapshot import SnapshotService

        protection_calls: list[str] = []
        original_capture = SnapshotService.capture_maintenance_protection

        def capture_spy(self, *args, **kwargs):
            protection_calls.append("capture")
            return original_capture(self, *args, **kwargs)

        with patch.object(
            ctx["restore_core"], "prepare", side_effect=prepare_then_rebind
        ), patch.object(
            SnapshotService, "capture_maintenance_protection", capture_spy
        ), move_spy:
            result = api.confirm_restore(
                {
                    "request_id": "r1-prep-confirm",
                    "operation_id": ref["operation_id"],
                    "generation": ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                wait_op(host, result, timeout=30.0)
        assert moves == [], "rebind during prepare moved live files"
        assert protection_calls == [], "rebind during prepare captured protection"
        assert ctx["ledger"].load().get("restore") is None


def test_rebound_page_invalidates_download_selection_before_verify(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "r1-selection")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        api, _ticket = _make_api(ctx)
        endpoint = host.webdav_store.load()
        ref = api.start_webdav_download(
            {
                "request_id": "r1-selection-download",
                "version_name": uploaded["name"],
                "endpoint_fingerprint": host._endpoint_fingerprint(endpoint),
            }
        )
        downloaded = wait_op(host, ref)
        assert downloaded["phase"] == "downloaded", downloaded
        selection_id = downloaded["selection"]["selection_id"]
        _rebind(api)
        result = api.start_restore_verify(
            {
                "request_id": "r1-selection-verify-new-page",
                "selection_id": selection_id,
                "password": None,
            }
        )
        assert isinstance(result, dict) and result.get("error"), result


def test_third_package_after_original_probe_rejects_successor_and_adopt(tmp_path):
    import continuity_host

    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        api, _ticket = _make_api(ctx)
        base, _uploaded = _seed_remote_successor(ctx)
        _status, binding = _status_external_binding(api, ctx)
        assert api.verify_backup_workbench_remote({"binding": binding})["verified"]
        status = api.get_backup_workbench_status()
        started = api.start_backup_workbench_continuation(
            {"binding": status["actions"]["continue_work"]["binding"]}
        )
        downloaded = wait_op(host, started)
        selection_id = downloaded["selection"]["selection_id"]
        verify_ref = api.start_restore_verify(
            {
                "request_id": "r1-third-succ-v",
                "selection_id": selection_id,
                "password": None,
            }
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        original = continuity_host.verify_remote_object
        injected = {"done": False}

        def probe_then_third(client, name, *, expected_size, expected_sha256):
            outcome = original(
                client,
                name,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
            )
            if not injected["done"]:
                injected["done"] = True
                third_path, third_snapshot = create_package(
                    ctx, "r1-late-undescribed", parent=base
                )
                _upload_package(
                    ctx, third_path, third_snapshot, descriptor=False
                )
            return outcome

        prepare_calls, prepare_spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with patch.object(
            continuity_host, "verify_remote_object", side_effect=probe_then_third
        ), prepare_spy, move_spy:
            with pytest.raises(mh.MaintenanceHostError):
                host.confirm_restore(
                    request_id="r1-third-succ-c",
                    operation_id=verify_ref["operation_id"],
                    generation=verify_ref["generation"],
                    confirmation_token=preview["preview"]["preview_id"],
                )
        assert injected["done"] is True
        assert prepare_calls == []
        assert moves == []


def test_third_package_after_original_probe_rejects_adopt(tmp_path):
    import continuity_host

    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        target, config = _target_config(host)
        base = ledger.scope_facts("webdav", target, config)["base"]
        edit_local(ctx, "分支甲")
        p1_path, p1_snapshot = create_package(ctx, "r1-adopt-p1", parent=base)
        p1 = _upload_package(ctx, p1_path, p1_snapshot, descriptor=True)
        edit_local(ctx, "分支乙")
        p2_path, p2_snapshot = create_package(ctx, "r1-adopt-p2", parent=base)
        _upload_package(ctx, p2_path, p2_snapshot, descriptor=True)
        chosen = host.perform_webdav_choice(
            "adopt_remote",
            selected_snapshot_id=p1_snapshot.snapshot_id,
        )
        downloaded = wait_op(host, chosen["download_operation"])
        selection_id = downloaded["selection"]["selection_id"]
        verify_ref = host.start_restore_verify(
            request_id="r1-adopt-v",
            selection_id=selection_id,
            password=None,
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        original = continuity_host.verify_remote_object
        injected = {"done": False}

        def probe_then_third(client, name, *, expected_size, expected_sha256):
            outcome = original(
                client,
                name,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
            )
            if not injected["done"]:
                injected["done"] = True
                third_path, third_snapshot = create_package(
                    ctx, "r1-adopt-late", parent=base
                )
                _upload_package(
                    ctx, third_path, third_snapshot, descriptor=False
                )
            return outcome

        prepare_calls, prepare_spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with patch.object(
            continuity_host, "verify_remote_object", side_effect=probe_then_third
        ), prepare_spy, move_spy:
            with pytest.raises(mh.MaintenanceHostError):
                host.confirm_restore(
                    request_id="r1-adopt-third-c",
                    operation_id=verify_ref["operation_id"],
                    generation=verify_ref["generation"],
                    confirmation_token=preview["preview"]["preview_id"],
                )
        assert injected["done"] is True
        assert prepare_calls == []
        assert moves == []


def test_finalize_preview_binding_keeps_old_anchor_when_saved_during_verify(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "r1-anchor")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        endpoint = host.webdav_store.load()
        downloaded = wait_op(
            host,
            host.start_webdav_download(
                request_id="r1-anchor-download",
                version_name=uploaded["name"],
                endpoint_fingerprint=host._endpoint_fingerprint(endpoint),
            ),
        )
        selection_id = downloaded["selection"]["selection_id"]
        original_preview = ctx["restore_core"].preview

        def preview_then_save(path, password, *, operation_id, cancel, progress):
            result = original_preview(
                path,
                password,
                operation_id=operation_id,
                cancel=cancel,
                progress=progress,
            )
            edit_local(ctx, "验证进行中保存")
            return result

        with patch.object(
            ctx["restore_core"], "preview", side_effect=preview_then_save
        ):
            verify_ref = host.start_restore_verify(
                request_id="r1-anchor-verify",
                selection_id=selection_id,
                password=None,
            )
            preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        prepare_calls, prepare_spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with prepare_spy, move_spy:
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host.confirm_restore(
                    request_id="r1-anchor-confirm",
                    operation_id=verify_ref["operation_id"],
                    generation=verify_ref["generation"],
                    confirmation_token=preview["preview"]["preview_id"],
                )
        assert caught.value.code in {
            "RESTORE_PREVIEW_STALE",
            "CONTINUITY_CHOICE_STALE",
        }
        assert prepare_calls == []
        assert moves == []


def test_missing_remote_origin_does_not_downgrade_to_unchecked(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "r1-missing-origin")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        selection_id, ref, preview = _manual_preview(
            ctx, name=uploaded["name"], request_id="r1-missing-origin"
        )
        host._remote_selections.pop(selection_id, None)
        prepare_calls, prepare_spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with prepare_spy, move_spy:
            with pytest.raises(mh.MaintenanceHostError):
                host.confirm_restore(
                    request_id="r1-missing-origin-c",
                    operation_id=ref["operation_id"],
                    generation=ref["generation"],
                    confirmation_token=preview["preview"]["preview_id"],
                )
        assert prepare_calls == []
        assert moves == []


@pytest.mark.parametrize("mutation", ["unsaved", "third_point"])
def test_rejected_confirm_cannot_revive_after_condition_cleared(tmp_path, mutation):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "r1-revive")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        selection_id, ref, preview = _manual_preview(
            ctx, name=uploaded["name"], request_id="r1-revive"
        )
        token = preview["preview"]["preview_id"]
        if mutation == "unsaved":
            host.set_continuity_unsaved_input(True)
        else:
            third_path, third_snapshot = create_package(ctx, "r1-revive-third")
            third_uploaded = _upload_package(
                ctx, third_path, third_snapshot, descriptor=False
            )
        with pytest.raises(mh.MaintenanceHostError):
            host.confirm_restore(
                request_id="r1-revive-first",
                operation_id=ref["operation_id"],
                generation=ref["generation"],
                confirmation_token=token,
            )
        if mutation == "unsaved":
            host.set_continuity_unsaved_input(False)
        else:
            (collection(state) / third_uploaded["name"]).unlink()
        prepare_calls, prepare_spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with prepare_spy, move_spy:
            with pytest.raises(mh.MaintenanceHostError):
                host.confirm_restore(
                    request_id="r1-revive-second",
                    operation_id=ref["operation_id"],
                    generation=ref["generation"],
                    confirmation_token=token,
                )
        assert prepare_calls == []
        assert moves == []


def test_reverify_same_selection_invalidates_old_preview_terminal(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "r1-reverify")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        api, _ticket = _make_api(ctx)
        _sel, ref1, preview1 = _manual_preview_via_api(
            ctx, api, uploaded["name"], "r1-reverify-first"
        )
        verify_ref2 = api.start_restore_verify(
            {
                "request_id": "r1-reverify-second",
                "selection_id": _sel,
                "password": None,
            }
        )
        preview2 = wait_op(host, verify_ref2)
        assert preview2["phase"] == "preview", preview2
        calls, spy = _with_prepare_spy(ctx)
        with spy:
            with pytest.raises(mh.MaintenanceHostError):
                host.confirm_restore(
                    request_id="r1-reverify-old-confirm",
                    operation_id=ref1["operation_id"],
                    generation=ref1["generation"],
                    confirmation_token=preview1["preview"]["preview_id"],
                )
        assert calls == []
        old_status = host.query({"operation_id": ref1["operation_id"], "generation": ref1["generation"]})
        assert old_status["status"]["phase"] == "error"
        assert old_status["status"]["preview"] is None


def test_rebind_during_install_quiesce_blocks_stop_and_move(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        api, _ticket = _make_api(ctx)
        _sel, ref, preview = _successor_preview_via_api(ctx, api, "r1-quiesce")
        before_name = _profile_name(ctx)

        class Hooks:
            def __init__(self):
                self.stop_called = False

            def wait_host_idle(self, cancel):
                _rebind(api)
                return True

            def stop_transport(self):
                self.stop_called = True
                return True

        hooks = Hooks()
        host._base_hooks = hooks
        host.hooks.base = hooks
        moves, move_spy = _movement_spies()
        with move_spy:
            result = api.confirm_restore(
                {
                    "request_id": "r1-quiesce-confirm",
                    "operation_id": ref["operation_id"],
                    "generation": ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                done = wait_op(host, result, timeout=30.0)
            else:
                done = result
        assert hooks.stop_called is False
        assert moves == []
        assert _profile_name(ctx) == before_name
        if isinstance(done, dict):
            if "error" in done:
                assert done["error"]["code"] in {
                    "CONTINUITY_CHOICE_STALE",
                    "RESTORE_PREVIEW_STALE",
                }
            else:
                assert done.get("phase") == "error", done


# -- WD5 R2: true empty archive and local selection confirmation ----------


def _empty_target_host(tmp_path, *, url, cert, package_path, snapshot):
    from app.local.backup_snapshot import SnapshotService
    from app.local.restore_service import RestoreCore
    from app.local.runtime import LocalRuntime
    import ssl
    import backup_chain as bc
    import continuity_store as cs
    import maintenance_host as mh
    import webdav_backup as wb
    import webdav_credentials as wc

    data_dir = tmp_path / "target" / "data"
    cred_root = tmp_path / "target" / "app-cred"
    runtime = LocalRuntime(data_dir, credential_root=cred_root)
    runtime.prepare()
    connection = sqlite3.connect(str(runtime.db_path))
    try:
        profile_rows = connection.execute(
            "SELECT COUNT(*) FROM local_profile"
        ).fetchone()[0]
        continuity_rows = connection.execute(
            "SELECT COUNT(*) FROM local_continuity_state"
        ).fetchone()[0]
    finally:
        connection.close()
    assert profile_rows == 0 and continuity_rows == 0
    store = wc.WebdavCredentialStore(tmp_path / "target" / "webdav-cred")
    store.save(url=url, username="teacher", password="dav-pass")
    ledger = cs.ContinuityStore(tmp_path / "target" / "continuity-cred")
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

    snapshot_service = SnapshotService(
        runtime,
        app_version="WD5-R2-test",
        source_identity={"fixture": "wd5-r2"},
    )
    core = RestoreCore(
        runtime,
        app_version="WD5-R2-test",
        source_identity={"fixture": "wd5-r2"},
    )
    host = mh.MaintenanceHost(
        backup_service=snapshot_service,
        restore_core=core,
        app_version="WD5-R2-test",
        source_identity={"fixture": "wd5-r2"},
        webdav_store=store,
        webdav_client_factory=factory,
        webdav_work_root=tmp_path / "target" / "work",
        schedule_store=bc.ScheduleStore(tmp_path / "target" / "schedule-cred"),
        continuity_store=ledger,
    )
    return {
        "tmp_path": tmp_path / "target",
        "state": None,
        "store": store,
        "ledger": ledger,
        "host": host,
        "runtime": runtime,
        "backup": snapshot_service,
        "restore_core": core,
        "factory": factory,
    }


def _upload_encrypted_package_for_empty(tmp_path, package_path, snapshot, url, cert):
    import ssl
    import webdav_backup as wb
    from webdav_credentials import WebdavEndpoint

    endpoint = WebdavEndpoint(
        url=url, username="teacher", password="dav-pass"
    )
    trust = ssl.create_default_context(cafile=str(cert))
    client = wb.WebdavClient(
        endpoint,
        ssl_context=trust,
        connect_timeout=5.0,
        io_timeout=5.0,
        operation_timeout=30.0,
        rate_bytes_per_second=0,
    )
    uploaded = client.upload(
        package_path,
        snapshot.snapshot_id,
        created_at=str(snapshot.manifest["created_at"]),
        cancel=threading.Event(),
    )
    assert uploaded.verified is True and uploaded.name == uploaded.proof_name
    return uploaded.name


def test_true_empty_archive_manual_webfav_encrypted_end_to_end(tmp_path):
    from app.local.runtime import LocalRuntime
    from app.local import profile_service
    from test_wd3_host import init_runtime
    from test_wd3_webdav import running_server

    package_name_holder = {}
    (tmp_path / "server").mkdir()
    with running_server(tmp_path / "server") as (state, cert, port):
        source_runtime, source_backup = init_runtime(tmp_path / "source")
        try:
            pkg_path = tmp_path / "source-empty-target.kgmbackup"
            snapshot = source_backup.create(
                pkg_path,
                password="empty-pass",
                cancel=threading.Event(),
            )
            url = f"https://127.0.0.1:{port}/dav/"
            uploaded_name = _upload_encrypted_package_for_empty(
                tmp_path, pkg_path, snapshot, url, cert
            )
            ctx = _empty_target_host(
                tmp_path,
                url=url,
                cert=cert,
                package_path=pkg_path,
                snapshot=snapshot,
            )
            host, ledger, runtime = ctx["host"], ctx["ledger"], ctx["runtime"]
            try:
                api, _ticket = _make_api(ctx)
                endpoint = ctx["store"].load()
                download_ref = api.start_webdav_download(
                    {
                        "request_id": "r2-empty-download",
                        "version_name": uploaded_name,
                        "endpoint_fingerprint": host._endpoint_fingerprint(endpoint),
                    }
                )
                downloaded = wait_op(host, download_ref)
                assert downloaded["phase"] == "downloaded", downloaded
                selection_id = downloaded["selection"]["selection_id"]
                wrong_ref = api.start_restore_verify(
                    {
                        "request_id": "r2-empty-wrong",
                        "selection_id": selection_id,
                        "password": "wrong-pass",
                    }
                )
                assert isinstance(wrong_ref, dict) and "error" not in wrong_ref, wrong_ref
                wrong_status = _wait_host_phase(
                    host, wrong_ref, {"password", "error"}
                )
                assert wrong_status["phase"] == "password", wrong_status
                assert wrong_status["error"]["code"] == "WRONG_PASSWORD"
                preview_ref = api.start_restore_verify(
                    {
                        "request_id": "r2-empty-right",
                        "selection_id": selection_id,
                        "password": "empty-pass",
                    }
                )
                preview = wait_op(host, preview_ref)
                assert preview["phase"] == "preview", preview
                confirm_ref = api.confirm_restore(
                    {
                        "request_id": "r2-empty-confirm",
                        "operation_id": preview_ref["operation_id"],
                        "generation": preview_ref["generation"],
                        "confirmation_token": preview["preview"]["preview_id"],
                    }
                )
                done = wait_op(host, confirm_ref, timeout=30.0)
                assert done["phase"] == "completed", done
                assert _profile_name(
                    {"runtime": runtime}
                ) == "WD3 宿主教师"
                assert list(
                    Path(runtime.data_dir).parent.rglob("pre-restore.kgmbackup")
                )
                raw = ledger.load()
                assert raw["last_restore_completed"]["trusted_adoption"] is False
                target_key = __import__("continuity_store").target_key(
                    "webdav", endpoint.url, endpoint.username
                )
                config_gen = host._endpoint_config_generation(
                    endpoint, ctx["store"]
                )
                facts = ledger.scope_facts("webdav", target_key, config_gen)
                assert facts["base"] is None
                assert facts["coverage"]["k"] is None
                assert facts["manual_origin"]["snapshot_id"] == snapshot.snapshot_id
                # Cold reopen of installed empty-target archive.
                host.retire()
                runtime.dispose()
                reopened = LocalRuntime(
                    runtime.data_dir,
                    credential_root=runtime.credential_root,
                )
                reopened.prepare()
                try:
                    session = reopened.session()
                    try:
                        payload = profile_service.read_context(session)
                        assert payload["profile"]["display_name"] == "WD3 宿主教师"
                    finally:
                        session.close()
                finally:
                    reopened.dispose()
            finally:
                try:
                    host.retire()
                except Exception:
                    pass
                try:
                    runtime.dispose()
                except Exception:
                    pass
        finally:
            source_runtime.dispose()


def test_empty_archive_initialized_after_preview_rejects_before_prepare(tmp_path):
    from test_wd3_host import init_runtime
    from app.local import profile_service
    from app.local.normalize import normalize_initialization
    from test_wd3_host import edit_local
    from test_wd3_webdav import running_server
    from datetime import date

    (tmp_path / "server").mkdir()
    with running_server(tmp_path / "server") as (state, cert, port):
        source_runtime, source_backup = init_runtime(tmp_path / "source")
        try:
            pkg_path = tmp_path / "empty-then-init.kgmbackup"
            snapshot = source_backup.create(
                pkg_path, password=None, cancel=threading.Event()
            )
            url = f"https://127.0.0.1:{port}/dav/"
            uploaded_name = _upload_encrypted_package_for_empty(
                tmp_path, pkg_path, snapshot, url, cert
            )
            ctx = _empty_target_host(
                tmp_path, url=url, cert=cert,
                package_path=pkg_path, snapshot=snapshot,
            )
            host, runtime = ctx["host"], ctx["runtime"]
            try:
                api, _ticket = _make_api(ctx)
                endpoint = ctx["store"].load()
                downloaded = wait_op(
                    host,
                    api.start_webdav_download(
                        {
                            "request_id": "r2-empty-init-download",
                            "version_name": uploaded_name,
                            "endpoint_fingerprint": host._endpoint_fingerprint(endpoint),
                        }
                    ),
                )
                selection_id = downloaded["selection"]["selection_id"]
                preview_ref = api.start_restore_verify(
                    {
                        "request_id": "r2-empty-init-verify",
                        "selection_id": selection_id,
                        "password": None,
                    }
                )
                preview = wait_op(host, preview_ref)
                assert preview["phase"] == "preview", preview
                # Initialise target archive after preview; old confirmation must fail.
                session = runtime.session()
                try:
                    profile_service.initialize(
                        session,
                        normalize_initialization(
                            request_id="88888888-8888-4888-8888-888888888888",
                            display_name="空档后建档",
                            class_name="小一班",
                            grade="small",
                            term_name="秋季学期",
                            start_date="2026-09-07",
                            end_date="2026-10-30",
                            school_name="合成幼儿园",
                        ),
                        as_of_date=date(2026, 9, 8),
                    )
                    session.commit()
                finally:
                    session.close()
                calls, spy = _with_prepare_spy(ctx)
                moves, move_spy = _movement_spies()
                with spy, move_spy:
                    result = api.confirm_restore(
                        {
                            "request_id": "r2-empty-init-confirm",
                            "operation_id": preview_ref["operation_id"],
                            "generation": preview_ref["generation"],
                            "confirmation_token": preview["preview"]["preview_id"],
                        }
                    )
                    if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                        wait_op(host, result, timeout=30.0)
                assert isinstance(result, dict) and result.get("error"), result
                assert calls == []
                assert moves == []
                assert _profile_name(ctx) == "空档后建档"
            finally:
                try:
                    host.retire()
                except Exception:
                    pass
                try:
                    runtime.dispose()
                except Exception:
                    pass
        finally:
            source_runtime.dispose()


def test_existing_archive_without_continuity_row_still_rejects_manual(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "r2-no-ledger")
        uploaded = _upload_package(ctx, pkg_path, snapshot, descriptor=False)
        connection = sqlite3.connect(str(ctx["runtime"].db_path))
        try:
            connection.execute("DELETE FROM local_continuity_state")
            connection.commit()
        finally:
            connection.close()
        api, _ticket = _make_api(ctx)
        endpoint = ctx["store"].load()
        downloaded = wait_op(
            host,
            api.start_webdav_download(
                {
                    "request_id": "r2-no-ledger-download",
                    "version_name": uploaded["name"],
                    "endpoint_fingerprint": host._endpoint_fingerprint(endpoint),
                }
            ),
        )
        selection_id = downloaded["selection"]["selection_id"]
        result = api.start_restore_verify(
            {
                "request_id": "r2-no-ledger-verify",
                "selection_id": selection_id,
                "password": None,
            }
        )
        if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
            status = wait_op(host, result)
            assert status["phase"] == "error", status
        else:
            assert isinstance(result, dict) and result.get("error"), result


@pytest.mark.parametrize("mutation", ["local_save", "unsaved"])
def test_local_selection_preview_invalidates_before_prepare(tmp_path, mutation):
    with real_host(tmp_path, restore=True) as ctx:
        state, host = ctx["state"], ctx["host"]
        pkg_path, snapshot = create_package(ctx, "r2-local-selection")
        api, ticket = _make_api(ctx)
        selection = host.register_selection(pkg_path, pkg_path.name, False)
        selection_id = selection["selection_id"]
        verify_ref = api.start_restore_verify(
            {
                "request_id": f"r2-local-{mutation}-v",
                "selection_id": selection_id,
                "password": None,
            }
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        if mutation == "local_save":
            edit_local(ctx, "本地包预览后保存")
        else:
            synced = api.set_backup_workbench_unsaved_input(
                {
                    "seq": 1,
                    "unsaved_input": True,
                    "page_ticket": ticket,
                }
            )
            assert synced.get("ok") is True, synced
        calls, spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with spy, move_spy:
            result = api.confirm_restore(
                {
                    "request_id": f"r2-local-{mutation}-c",
                    "operation_id": verify_ref["operation_id"],
                    "generation": verify_ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                wait_op(host, result, timeout=30.0)
        assert isinstance(result, dict) and result.get("error"), result
        assert calls == [], f"local {mutation} reached prepare"
        assert moves == []
        assert ctx["ledger"].load().get("restore") is None


def test_local_selection_confirm_works_without_ledger_or_remote_target(tmp_path):
    from test_wd3_host import init_runtime

    runtime, backup = init_runtime(tmp_path / "runtime")
    try:
        pkg_path, snapshot = None, None
        from app.local.restore_service import RestoreCore
        import maintenance_host as mh

        # Create package from initialized runtime, then restore it into a fresh
        # initialized target with no continuity ledger or WebDAV store.
        pkg_path = tmp_path / "local-no-ledger.kgmbackup"
        snapshot = backup.create(
            pkg_path, password=None, cancel=threading.Event()
        )
        target_runtime, target_backup = init_runtime(tmp_path / "target")
        try:
            restore_core = RestoreCore(
                target_runtime,
                app_version="WD5-R2-test",
                source_identity={"fixture": "wd5-r2"},
            )
            host = mh.MaintenanceHost(
                backup_service=target_backup,
                restore_core=restore_core,
                app_version="WD5-R2-test",
                source_identity={"fixture": "wd5-r2"},
                continuity_store=None,
            )
            try:
                selection = host.register_selection(
                    pkg_path, pkg_path.name, False
                )
                verify_ref = host.start_restore_verify(
                    request_id="r2-noledger-v",
                    selection_id=selection["selection_id"],
                    password=None,
                )
                preview = wait_op(host, verify_ref)
                assert preview["phase"] == "preview", preview
                confirm_ref = host.confirm_restore(
                    request_id="r2-noledger-c",
                    operation_id=verify_ref["operation_id"],
                    generation=verify_ref["generation"],
                    confirmation_token=preview["preview"]["preview_id"],
                )
                done = wait_op(host, confirm_ref, timeout=30.0)
                assert done["phase"] == "completed", done
                assert _profile_name({"runtime": target_runtime}) == "WD3 宿主教师"
            finally:
                host.retire()
        finally:
            target_runtime.dispose()
    finally:
        runtime.dispose()


def test_local_selection_original_page_binding_rejects_stale_pages(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        host = ctx["host"]
        pkg_path, _snapshot = create_package(ctx, "r2-local-page")
        api, _ticket = _make_api(ctx)
        selection = host.register_selection(pkg_path, pkg_path.name, False)
        selection_id = selection["selection_id"]
        _rebind(api)
        rejected = api.start_restore_verify(
            {
                "request_id": "r2-local-page-old-verify",
                "selection_id": selection_id,
                "password": None,
            }
        )
        assert isinstance(rejected, dict) and rejected.get("error"), rejected
        assert rejected["error"]["code"] == "CONTINUITY_CHOICE_STALE"
        # A selection registered on the current page can preview; a later
        # page rebind rejects confirmation before prepare.
        selection2 = host.register_selection(pkg_path, pkg_path.name, False)
        verify_ref = api.start_restore_verify(
            {
                "request_id": "r2-local-page-verify",
                "selection_id": selection2["selection_id"],
                "password": None,
            }
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        _rebind(api)
        calls, spy = _with_prepare_spy(ctx)
        moves, move_spy = _movement_spies()
        with spy, move_spy:
            result = api.confirm_restore(
                {
                    "request_id": "r2-local-page-confirm",
                    "operation_id": verify_ref["operation_id"],
                    "generation": verify_ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                wait_op(host, result, timeout=30.0)
        assert isinstance(result, dict) and result.get("error"), result
        assert calls == []
        assert moves == []


@pytest.mark.parametrize("race", ["local_save", "unsaved"])
def test_local_selection_exclusive_barrier_rechecks_before_protection(tmp_path, race):
    with real_host(tmp_path, restore=True) as ctx:
        host = ctx["host"]
        pkg_path, _snapshot = create_package(ctx, "r2-local-exclusive")
        api, _ticket = _make_api(ctx)
        selection = host.register_selection(pkg_path, pkg_path.name, False)
        verify_ref = api.start_restore_verify(
            {
                "request_id": f"r2-local-excl-{race}-v",
                "selection_id": selection["selection_id"],
                "password": None,
            }
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        before_name = _profile_name(ctx)
        original_prepare = ctx["restore_core"].prepare
        from app.local.backup_snapshot import SnapshotService

        protection_calls: list[str] = []
        original_capture = SnapshotService.capture_maintenance_protection

        def capture_spy(self, *args, **kwargs):
            protection_calls.append("capture")
            return original_capture(self, *args, **kwargs)

        def prepare_then_race(preview_obj, *, cancel, progress):
            prepared = original_prepare(
                preview_obj, cancel=cancel, progress=progress
            )
            if race == "local_save":
                edit_local(ctx, "本地独占前又保存")
            else:
                host.set_continuity_unsaved_input(True)
            return prepared

        moves, move_spy = _movement_spies()
        with patch.object(
            ctx["restore_core"], "prepare", side_effect=prepare_then_race
        ), patch.object(
            SnapshotService, "capture_maintenance_protection", capture_spy
        ), move_spy:
            result = api.confirm_restore(
                {
                    "request_id": f"r2-local-excl-{race}-c",
                    "operation_id": verify_ref["operation_id"],
                    "generation": verify_ref["generation"],
                    "confirmation_token": preview["preview"]["preview_id"],
                }
            )
            if isinstance(result, dict) and result.get("operation_id") and "error" not in result:
                done = wait_op(host, result, timeout=30.0)
            else:
                done = result
        assert moves == []
        assert protection_calls == []
        expected_name = "本地独占前又保存" if race == "local_save" else before_name
        assert _profile_name(ctx) == expected_name
        assert ctx["ledger"].load().get("restore") is None
        if isinstance(done, dict):
            if "error" in done:
                assert done["error"]["code"] in {
                    "RESTORE_PREVIEW_STALE",
                    "CONTINUITY_CHOICE_STALE",
                    "CONTINUITY_UNSAVED_INPUT",
                }
            else:
                assert done.get("phase") == "error", done
