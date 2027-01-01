"""WD3 G2-03 teacher four-path choice actions on real host/HTTPS."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

import continuity_host
import continuity_relations as relations
import maintenance_host as mh
from test_wd3_host import (
    _target_config,
    create_package,
    edit_local,
    publish_remote_package,
    publish_root,
    real_host,
    wait_check,
    wait_op,
)


def _seed_divergence(ctx):
    host, state, ledger = ctx["host"], ctx["state"], ctx["ledger"]
    target, config = _target_config(host)
    facts = ledger.scope_facts("webdav", target, config)
    base = facts["base"]
    edit_local(ctx, "分支甲")
    p1_path, p1_snapshot = create_package(ctx, "branch-p1", parent=base)
    p1 = publish_remote_package(ctx, p1_path, p1_snapshot)
    edit_local(ctx, "分支乙")
    p2_path, p2_snapshot = create_package(ctx, "branch-p2", parent=base)
    p2 = publish_remote_package(ctx, p2_path, p2_snapshot)
    return {
        "target": target,
        "config": config,
        "base": base,
        "p1": p1,
        "p2": p2,
        "labels": {
            p1["point"]["snapshot_id"]: "分支甲",
            p2["point"]["snapshot_id"]: "分支乙",
        },
    }


def _remote_digests(state):
    return {
        path.name: _stream_sha_size(path)
        for path in ctx_collection(state).iterdir()
    }


def ctx_collection(state):
    return state.root.joinpath("dav")


def _stream_sha_size(path: Path) -> tuple[str, int]:
    import hashlib

    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size

def _profile_name(ctx) -> str:
    connection = sqlite3.connect(str(Path(ctx["runtime"].db_path)), timeout=10)
    try:
        row = connection.execute(
            "SELECT display_name FROM local_profile"
        ).fetchone()
        return str(row[0])
    finally:
        connection.close()


def test_later_records_reminder_verifies_remote_and_blocks_publish(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        info = _seed_divergence(ctx)
        before = _remote_digests(state)
        state.requests.clear()
        later = host.perform_webdav_choice("later")
        assert later["choice"] == "later"
        assert later["protection"] is None
        assert later["requires_confirmation"] is False
        assert later["check"]["classification"] == "needs_wd3"
        assert later["check"]["reason"] == "MULTIPLE_BRANCHES"
        facts = ledger.scope_facts("webdav", info["target"], info["config"])
        assert facts["choice"]["choice"] == "later"
        assert facts["choice"]["invalidated"] is False
        assert facts["choice"]["viewed_branches"] == sorted(
            [
                info["p1"]["point"]["snapshot_id"],
                info["p2"]["point"]["snapshot_id"],
            ]
        )
        assert _remote_digests(state) == before
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        # Remote originals were actually streamed and verified in this action.
        assert any(
            r["method"] == "GET" and r["path"].endswith(".kgmbackup")
            for r in state.requests
        )
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.start_webdav_backup(
                request_id="later-blocked",
                password=None,
                explicit_plaintext=True,
            )
        assert caught.value.code == "WEBDAV_CHECK_BLOCKED"


def test_keep_both_protects_local_preserves_remote_and_new_branch_invalidates(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        info = _seed_divergence(ctx)
        target, config = info["target"], info["config"]
        before = _remote_digests(state)
        # Protection failure must not record a choice or overwrite anything.
        with patch.object(
            ctx["backup"],
            "create",
            side_effect=RuntimeError("synthetic disk full"),
        ):
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host.perform_webdav_choice(
                    "keep_both",
                    protection_path=tmp_path / "failed.kgmbackup",
                )
            assert caught.value.code == "CONTINUITY_PROTECTION_FAILED"
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"] is None
        assert _remote_digests(state) == before
        assert not (tmp_path / "failed.kgmbackup").exists()
        # Unsaved input also blocks before any protection choice is recorded.
        host.set_continuity_unsaved_input(True)
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.perform_webdav_choice(
                "keep_both",
                protection_path=tmp_path / "unsaved.kgmbackup",
            )
        assert caught.value.code == "CONTINUITY_UNSAVED_INPUT"
        host.set_continuity_unsaved_input(False)

        protect = tmp_path / "keep-both.kgmbackup"
        state.requests.clear()
        kept = host.perform_webdav_choice(
            "keep_both", protection_path=protect
        )
        assert protect.is_file() and protect.stat().st_size > 0
        assert kept["protection"]["verified"] is True
        assert kept["protection"]["sha256"]
        assert kept["choice"] == "keep_both"
        assert kept["check"]["classification"] == "needs_wd3"
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["choice"] == "keep_both"
        assert facts["choice"]["local_n"] == 2
        assert facts["choice"]["retained_branches"] == sorted(
            [
                info["p1"]["point"]["snapshot_id"],
                info["p2"]["point"]["snapshot_id"],
            ]
        )
        assert facts["base"]["snapshot_id"] == info["base"]["snapshot_id"]
        assert facts["inherited_point"]["snapshot_id"] == info["base"]["snapshot_id"]
        assert _remote_digests(state) == before
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        # A new remote branch invalidates the old choice after re-verification.
        state.requests.clear()
        third_path, third_snapshot = create_package(
            ctx, "branch-third", parent=info["base"]
        )
        publish_remote_package(ctx, third_path, third_snapshot)
        verified = host.verify_webdav_remote_package(None, password=None)
        assert verified["verified"] is True
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["invalidated"] is True
        assert facts["choice"]["invalidation_reason"] == "RELATION_BRANCH_CHANGED"
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.perform_webdav_choice(
                "keep_both",
                protection_path=tmp_path / "stale-choice.kgmbackup",
                viewed_branches=[
                    info["p1"]["point"]["snapshot_id"],
                    info["p2"]["point"]["snapshot_id"],
                ],
            )
        assert caught.value.code == "CONTINUITY_CHOICE_STALE"


def test_continue_local_retains_branches_and_publishes_from_actual_parent(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        info = _seed_divergence(ctx)
        target, config = info["target"], info["config"]
        before = _remote_digests(state)
        protect = tmp_path / "continue-local.kgmbackup"
        state.requests.clear()
        cont = host.perform_webdav_choice(
            "continue_local", protection_path=protect
        )
        assert protect.is_file()
        assert cont["protection"]["verified"] is True
        assert cont["choice"] == "continue_local"
        assert cont["retained_branches"] == sorted(
            [
                info["p1"]["point"]["snapshot_id"],
                info["p2"]["point"]["snapshot_id"],
            ]
        )
        assert cont["source"] == {
            "state": "parent",
            "parent_snapshot_id": info["base"]["snapshot_id"],
            "parent_package_sha256": info["base"]["package_sha256"],
        }
        assert cont["check"]["classification"] == "safe_same_source", cont["check"]
        assert cont["check"]["reason"] == "TEACHER_CONTINUE_LOCAL"
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["invalidated"] is False
        assert facts["choice"]["retained_branches"] == cont["retained_branches"]
        assert facts["choice"]["local_n"] == 2
        # Publishing a new local point now works and inherits only root.
        op = wait_op(
            host,
            host.start_webdav_backup(
                request_id="continue-publish",
                password=None,
                explicit_plaintext=True,
            ),
        )
        assert op["phase"] == "completed", op
        new_name = op["_webdav_version"]
        raw_desc = (ctx_collection(state) / (new_name + ".continuity.json")).read_bytes()
        parsed = relations.parse_descriptor(raw_desc, expected_package_name=new_name)
        assert [(p.snapshot_id, p.package_sha256) for p in parsed.parents] == [
            (info["base"]["snapshot_id"], info["base"]["package_sha256"])
        ]
        # Remote original branch objects are byte-identical.
        after = _remote_digests(state)
        for name in before:
            assert after[name] == before[name]
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["base"]["snapshot_id"] == info["base"]["snapshot_id"]
        assert facts["inherited_point"]["snapshot_id"] == parsed.snapshot_id
        assert parsed.snapshot_id in facts["own_published"]
        detail = ledger.operation_detail(op["operation_id"])
        assert detail["package_verified"] is True
        assert detail["descriptor_state"] == "complete"
        assert detail["relation_state"] == "complete"
        assert facts["coverage"]["k"] == detail["n"]
        # The new branch invalidates the old choice on the next check.
        after_check = wait_check(host)
        assert after_check["classification"] == "needs_wd3"
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["invalidated"] is True


def test_protection_failure_and_local_save_during_protection(tmp_path):
    with real_host(tmp_path) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        info = _seed_divergence(ctx)
        target, config = info["target"], info["config"]
        first = host.perform_webdav_choice(
            "keep_both", protection_path=tmp_path / "first.kgmbackup"
        )
        assert first["choice"] == "keep_both"
        host.set_continuity_unsaved_input(True)
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["invalidated"] is True
        assert facts["choice"]["invalidation_reason"] == "UNSAVED_INPUT"
        host.set_continuity_unsaved_input(False)
        second = host.perform_webdav_choice(
            "keep_both", protection_path=tmp_path / "second.kgmbackup"
        )
        assert second["choice"] == "keep_both"
        original_create = ctx["backup"].create

        def create_then_save(path, **kwargs):
            result = original_create(path, **kwargs)
            edit_local(ctx, "保护期间又保存")
            return result

        race_path = tmp_path / "race.kgmbackup"
        with patch.object(
            ctx["backup"], "create", side_effect=create_then_save
        ):
            with pytest.raises(mh.MaintenanceHostError) as caught:
                host.perform_webdav_choice(
                    "continue_local", protection_path=race_path
                )
            assert caught.value.code == "CONTINUITY_CHOICE_STALE"
        # The protection package itself is preserved even though the old
        # choice cannot be used for the changed local content.
        assert race_path.is_file() and race_path.stat().st_size > 0
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["choice"] == "keep_both"
        assert facts["choice"]["invalidated"] is True
        assert facts["choice"]["invalidation_reason"] == "LOCAL_CHANGED"
        # Old local choice cannot authorize publish; the new N is unverified.
        with pytest.raises(mh.MaintenanceHostError):
            host.start_webdav_backup(
                request_id="after-race-publish",
                password=None,
                explicit_plaintext=True,
            )


def test_adopt_remote_uses_confirmed_restore_protection_and_cold_reopen(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        info = _seed_divergence(ctx)
        target, config = info["target"], info["config"]
        chosen = info["p1"]
        before = _remote_digests(state)
        state.requests.clear()
        adopted = host.perform_webdav_choice(
            "adopt_remote",
            selected_snapshot_id=chosen["point"]["snapshot_id"],
        )
        assert adopted["requires_confirmation"] is True
        assert adopted["choice"] == "adopt_remote"
        assert adopted["protection"] is None
        assert adopted["recorded"]["selected_snapshot_id"] == chosen["point"]["snapshot_id"]
        op = wait_op(host, adopted["download_operation"])
        assert op["phase"] == "downloaded", op
        selection = op.get("selection") or {}
        selection_id = selection.get("selection_id")
        assert selection_id
        # Downloading/choosing never auto-installs or writes remote originals.
        assert _profile_name(ctx) == "分支乙"
        assert _remote_digests(state) == before
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["choice"] == "adopt_remote"
        assert facts["choice"]["selected_snapshot_id"] == chosen["point"]["snapshot_id"]
        assert facts["choice"]["invalidated"] is False
        # Existing confirmed restore: verify -> preview -> confirm -> protect.
        verify_ref = host.start_restore_verify(
            request_id="adopt-verify",
            selection_id=selection_id,
            password=None,
        )
        preview_op = wait_op(host, verify_ref)
        assert preview_op["phase"] == "preview", preview_op
        token = (preview_op.get("preview") or {}).get("preview_id")
        assert token
        confirm_ref = host.confirm_restore(
            request_id="adopt-confirm",
            operation_id=verify_ref["operation_id"],
            generation=verify_ref["generation"],
            confirmation_token=token,
        )
        done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "completed", done
        assert done.get("protection") is not None
        assert _profile_name(ctx) == "分支甲"
        # Trusted adoption records the actual parent/choice point for new G.
        new_facts = ledger.scope_facts("webdav", target, config)
        assert new_facts["base"]["snapshot_id"] == chosen["point"]["snapshot_id"]
        assert (
            new_facts["inherited_point"]["snapshot_id"]
            == chosen["point"]["snapshot_id"]
        )
        # Old generation scope keeps the teacher choice for cold traceability.
        raw = ledger.load()
        choices = [
            scope.get("choice")
            for scope in (raw.get("scopes") or {}).values()
            if isinstance(scope, dict)
            and isinstance(scope.get("choice"), dict)
            and scope["choice"].get("choice") == "adopt_remote"
        ]
        assert choices
        # New cold runtime at the same isolated data root opens restored data.
        runtime = ctx["runtime"]
        host.retire()
        runtime.dispose()
        from app.local.runtime import LocalRuntime

        reopened = LocalRuntime(
            tmp_path / "runtime" / "data",
            credential_root=tmp_path / "runtime" / "app-cred",
        )
        reopened.prepare()
        try:
            session = reopened.session()
            try:
                from app.local import profile_service

                payload = profile_service.read_context(session)
                assert payload["profile"]["display_name"] == "分支甲"
            finally:
                session.close()
        finally:
            reopened.dispose()


def test_adopt_confirm_rechecks_remote_set_and_invalidates_choice(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        info = _seed_divergence(ctx)
        target, config = info["target"], info["config"]
        chosen = info["p1"]
        adopted = host.perform_webdav_choice(
            "adopt_remote",
            selected_snapshot_id=chosen["point"]["snapshot_id"],
        )
        download = wait_op(host, adopted["download_operation"])
        assert download["phase"] == "downloaded"
        selection_id = download["selection"]["selection_id"]
        verify_ref = host.start_restore_verify(
            request_id="adopt3-verify",
            selection_id=selection_id,
            password=None,
        )
        preview_op = wait_op(host, verify_ref)
        token = preview_op["preview"]["preview_id"]
        # A third branch arrives after preview; confirm must recheck and stop.
        third_path, third_snapshot = create_package(
            ctx, "branch-late-third", parent=info["base"]
        )
        publish_remote_package(ctx, third_path, third_snapshot)
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.confirm_restore(
                request_id="adopt3-confirm",
                operation_id=verify_ref["operation_id"],
                generation=verify_ref["generation"],
                confirmation_token=token,
            )
        assert caught.value.code == "CONTINUITY_CHOICE_STALE"
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["choice"]["invalidated"] is True
        assert _profile_name(ctx) == "分支乙"




def test_manual_restore_without_wd3_choice_is_allowed_and_untrusted(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        pkg_path, snapshot = create_package(ctx, "manual-root")
        created_at = str(snapshot.manifest["created_at"])
        client = ctx["factory"](ctx["store"].load())
        uploaded = client.upload(
            pkg_path,
            snapshot.snapshot_id,
            created_at=created_at,
            cancel=__import__("threading").Event(),
        )
        assert uploaded.verified is True
        # Even when a descriptor object exists, ordinary manual restore must
        # not read it or treat it as proof.
        import continuity_actions

        descriptor = continuity_actions.descriptor_for_snapshot(
            snapshot_id=snapshot.snapshot_id,
            family_id=snapshot.lineage_id,
            device_id="dev_manualdevice123456",
            created_at=created_at,
            package_name=uploaded.name,
            package_bytes=int(snapshot.size),
            package_sha256=snapshot.sha256,
            source={"state": "root"},
        )
        (ctx_collection(state) / (uploaded.name + ".continuity.json")).write_bytes(
            descriptor
        )
        edit_local(ctx, "手工恢复前改动")
        # Ordinary manual download/preview/confirm, no WD3 choice exists.
        state.requests.clear()
        endpoint = ctx["store"].load()
        ref = host.start_webdav_download(
            request_id="manual-download",
            version_name=uploaded.name,
            endpoint_fingerprint=host._endpoint_fingerprint(endpoint),
        )
        downloaded = wait_op(host, ref)
        assert downloaded["phase"] == "downloaded", downloaded
        selection_id = downloaded["selection"]["selection_id"]
        verify_ref = host.start_restore_verify(
            request_id="manual-verify",
            selection_id=selection_id,
            password=None,
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview", preview
        token = preview["preview"]["preview_id"]
        confirm_ref = host.confirm_restore(
            request_id="manual-confirm",
            operation_id=verify_ref["operation_id"],
            generation=verify_ref["generation"],
            confirmation_token=token,
        )
        done = wait_op(host, confirm_ref, timeout=30.0)
        assert done["phase"] == "completed", done
        assert _profile_name(ctx) == "WD3 宿主教师"
        # Ordinary manual restore must not read descriptors or write remote.
        assert not any(
            r["method"] == "GET" and r["path"].endswith(".continuity.json")
            for r in state.requests
        )
        assert not any(
            r["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for r in state.requests
        )
        # It is not a proven WD3 parent / trusted adoption.
        raw = ledger.load()
        assert raw["last_restore_completed"]["trusted_adoption"] is False
        target, config = _target_config(host)
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["base"] is None
        assert facts["inherited_point"] is None
        assert facts["coverage"]["k"] is None
        assert facts["manual_origin"]["snapshot_id"] == snapshot.snapshot_id
        assert facts["manual_origin"]["package_sha256"] == snapshot.sha256
        assert facts["manual_origin"]["package_size"] == int(snapshot.size)
        assert facts["manual_origin"]["family_id"] == snapshot.lineage_id
        assert facts["manual_origin"]["installed_reopened"] is True
        # Explicit confirmation cannot happen before consent, wrong id, unsaved
        # input, or after a same-length remote replacement.
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.verify_webdav_remote_package(
                confirm_adopted_snapshot_id=snapshot.snapshot_id,
                password=None,
            )
        assert caught.value.code == "WEBDAV_CONSENT_REQUIRED"
        host.grant_webdav_continuity_consent()
        wait_check(host)
        host.set_continuity_unsaved_input(True)
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.verify_webdav_remote_package(
                confirm_adopted_snapshot_id=snapshot.snapshot_id,
                password=None,
            )
        assert caught.value.code == "CONTINUITY_UNSAVED_INPUT"
        host.set_continuity_unsaved_input(False)
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.verify_webdav_remote_package(
                confirm_adopted_snapshot_id="f" * 32,
                password=None,
            )
        assert caught.value.code in {
            "CONTINUITY_ORIGIN_MISMATCH",
            "CONTINUITY_ORIGIN_UNVERIFIED",
            "CONTINUITY_ORIGIN_INVALID",
        }
        assert ledger.scope_facts("webdav", target, config)["base"] is None
        remote_root = ctx_collection(state) / uploaded.name
        with remote_root.open("r+b") as handle:
            handle.seek(40)
            saved = handle.read(1)
            handle.seek(40)
            handle.write(bytes([saved[0] ^ 0xFF]))
        with pytest.raises(mh.MaintenanceHostError):
            host.verify_webdav_remote_package(
                confirm_adopted_snapshot_id=snapshot.snapshot_id,
                password=None,
            )
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["base"] is None
        assert facts["coverage"]["k"] is None
        with remote_root.open("r+b") as handle:
            handle.seek(40)
            handle.write(saved)
        result = host.verify_webdav_remote_package(
            confirm_adopted_snapshot_id=snapshot.snapshot_id,
            password=None,
        )
        assert result["verified"] is True and result["adopted"] is True, result
        assert result["state"] == "verified"
        assert result["check"]["classification"] == "safe_same_source"
        facts = ledger.scope_facts("webdav", target, config)
        assert facts["base"]["snapshot_id"] == snapshot.snapshot_id
        assert facts["base"]["package_sha256"] == snapshot.sha256
        assert facts["inherited_point"]["snapshot_id"] == snapshot.snapshot_id
        assert facts["coverage"]["k"] == int(snapshot.change_seq)
        assert facts["coverage"]["snapshot_id"] == snapshot.snapshot_id
        assert facts["coverage"]["package_sha256"] == snapshot.sha256
        assert facts["verified_packages"][snapshot.snapshot_id]["source_state"] == "root"
        assert facts["manual_origin"]["confirmed_at"] is not None


def test_old_wd3_adopt_selection_cannot_cross_wire_after_new_choice(tmp_path):
    with real_host(tmp_path, restore=True) as ctx:
        state, host, ledger = ctx["state"], ctx["host"], ctx["ledger"]
        publish_root(host, state)
        info = _seed_divergence(ctx)
        target, config = info["target"], info["config"]
        chosen = info["p1"]
        adopted = host.perform_webdav_choice(
            "adopt_remote",
            selected_snapshot_id=chosen["point"]["snapshot_id"],
        )
        download = wait_op(host, adopted["download_operation"])
        assert download["phase"] == "downloaded"
        selection_id = download["selection"]["selection_id"]
        verify_ref = host.start_restore_verify(
            request_id="crosswire-verify",
            selection_id=selection_id,
            password=None,
        )
        preview = wait_op(host, verify_ref)
        assert preview["phase"] == "preview"
        token = preview["preview"]["preview_id"]
        # A newer choice overwrites the choice token; old preview cannot cross.
        newer = host.perform_webdav_choice("later")
        assert newer["choice"] == "later"
        with pytest.raises(mh.MaintenanceHostError) as caught:
            host.confirm_restore(
                request_id="crosswire-confirm",
                operation_id=verify_ref["operation_id"],
                generation=verify_ref["generation"],
                confirmation_token=token,
            )
        assert caught.value.code == "CONTINUITY_CHOICE_STALE"
        assert _profile_name(ctx) == "分支乙"
        raw = ledger.load()
        assert raw.get("last_restore_completed") is None


def _make_device(root, *, url, cert, state, restore=True):
    import ssl
    import threading

    from test_wd3_host import init_runtime, wait_check
    import backup_chain as bc
    import continuity_store as cs
    import maintenance_host as mh
    import webdav_backup as wb
    import webdav_credentials as wc

    runtime, backup = init_runtime(root)
    store = wc.WebdavCredentialStore(root / "webdav-cred")
    store.save(
        url=url,
        username=state.username,
        password=state.password,
    )
    ledger = cs.ContinuityStore(root / "continuity-cred")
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
        webdav_store=store,
        webdav_client_factory=factory,
        webdav_work_root=root / "work",
        schedule_store=bc.ScheduleStore(root / "schedule-cred"),
        continuity_store=ledger,
    )
    return {
        "tmp_path": root,
        "state": state,
        "cert": cert,
        "runtime": runtime,
        "backup": backup,
        "store": store,
        "ledger": ledger,
        "host": host,
        "factory": factory,
        "restore_core": restore_core,
    }


def _manual_restore(host, *, version_name: str, request_id: str):
    from test_wd3_host import wait_op

    endpoint = host.webdav_store.load()
    ref = host.start_webdav_download(
        request_id=f"{request_id}-download",
        version_name=version_name,
        endpoint_fingerprint=host._endpoint_fingerprint(endpoint),
    )
    download = wait_op(host, ref)
    assert download["phase"] == "downloaded", download
    selection_id = download["selection"]["selection_id"]
    verify_ref = host.start_restore_verify(
        request_id=f"{request_id}-verify",
        selection_id=selection_id,
        password=None,
    )
    preview = wait_op(host, verify_ref)
    assert preview["phase"] == "preview", preview
    token = preview["preview"]["preview_id"]
    confirm_ref = host.confirm_restore(
        request_id=f"{request_id}-confirm",
        operation_id=verify_ref["operation_id"],
        generation=verify_ref["generation"],
        confirmation_token=token,
    )
    done = wait_op(host, confirm_ref, timeout=30.0)
    assert done["phase"] == "completed", done
    return done


def test_two_device_no_b_manual_origin_confirm_concurrent_siblings_and_choices(
    tmp_path,
):
    import threading

    from test_wd3_host import (
        collection,
        publish_root,
        wait_check,
        wait_op,
    )
    from test_wd3_webdav import running_server
    import webdav_backup as wb

    (tmp_path / "server").mkdir(exist_ok=True)
    with running_server(tmp_path / "server") as (state, cert, port):
        url = f"https://127.0.0.1:{port}/dav/"
        device_a = _make_device(
            tmp_path / "device-a", url=url, cert=cert, state=state
        )
        device_b = _make_device(
            tmp_path / "device-b", url=url, cert=cert, state=state
        )
        host_a, ledger_a = device_a["host"], device_a["ledger"]
        host_b, ledger_b = device_b["host"], device_b["ledger"]
        try:
            publish_root(host_a, state)
            target_a, config_a = _target_config(host_a)
            facts_a = ledger_a.scope_facts("webdav", target_a, config_a)
            root_point = facts_a["inherited_point"]
            root_sid = root_point["snapshot_id"]
            root_name = next(
                p.name
                for p in collection(state).iterdir()
                if p.name.endswith(".kgmbackup")
            )
            # B manually restores A's root: allowed, but remains untrusted and
            # does not establish base/K.
            state.requests.clear()
            _manual_restore(
                host_b, version_name=root_name, request_id="b-manual"
            )
            assert not any(
                r["method"] == "GET" and r["path"].endswith(".continuity.json")
                for r in state.requests
            )
            target_b, config_b = _target_config(host_b)
            facts_b = ledger_b.scope_facts("webdav", target_b, config_b)
            assert facts_b["manual_origin"]["snapshot_id"] == root_sid
            assert facts_b["manual_origin"]["package_sha256"] == root_point["package_sha256"]
            assert facts_b["base"] is None
            assert facts_b["coverage"]["k"] is None
            # Wrong installed identity cannot be confirmed.
            host_b.grant_webdav_continuity_consent()
            wait_check(host_b)
            with pytest.raises(mh.MaintenanceHostError):
                host_b.verify_webdav_remote_package(
                    confirm_adopted_snapshot_id="e" * 32,
                    password=None,
                )
            assert (
                ledger_b.scope_facts("webdav", target_b, config_b)["base"]
                is None
            )
            # Explicit full verification + confirm parameter establishes B/K.
            confirmed = host_b.verify_webdav_remote_package(
                confirm_adopted_snapshot_id=root_sid,
                password=None,
            )
            assert confirmed["verified"] is True
            assert confirmed["adopted"] is True
            assert confirmed["check"]["classification"] == "safe_same_source", (
                confirmed["check"]
            )
            facts_b = ledger_b.scope_facts("webdav", target_b, config_b)
            assert facts_b["base"]["snapshot_id"] == root_sid
            assert facts_b["inherited_point"]["snapshot_id"] == root_sid
            assert facts_b["coverage"]["k"] == root_point["change_seq"]
            assert facts_b["manual_origin"]["confirmed_at"] is not None
            assert facts_b["verified_packages"][root_sid]["source_state"] == "root"

            # Both devices start a real child from the same verified root.
            fact_a = ledger_a.scope_facts("webdav", target_a, config_a)
            assert fact_a["base"]["snapshot_id"] == root_sid
            edit_local(device_a, "A 子点")
            edit_local(device_b, "B 子点")
            barrier_start = threading.Barrier(2)
            barrier_done = threading.Barrier(2)
            gate = {"enabled": True}
            import ssl

            trust = ssl.create_default_context(cafile=str(cert))

            def shared_factory(endpoint):
                class GatedClient(wb.WebdavClient):
                    def upload(self, *args, **kwargs):
                        if gate["enabled"]:
                            barrier_start.wait(timeout=20.0)
                        result = super().upload(*args, **kwargs)
                        if gate["enabled"]:
                            barrier_done.wait(timeout=20.0)
                        return result

                return GatedClient(
                    endpoint,
                    ssl_context=trust,
                    connect_timeout=5.0,
                    io_timeout=5.0,
                    operation_timeout=30.0,
                    rate_bytes_per_second=0,
                )

            host_a.webdav_client_factory = shared_factory
            host_b.webdav_client_factory = shared_factory
            ref_a = host_a.start_webdav_backup(
                request_id="a-child",
                password=None,
                explicit_plaintext=True,
            )
            ref_b = host_b.start_webdav_backup(
                request_id="b-child",
                password=None,
                explicit_plaintext=True,
            )
            op_a = wait_op(host_a, ref_a)
            op_b = wait_op(host_b, ref_b)
            gate["enabled"] = False
            assert op_a["phase"] == "completed", op_a
            assert op_b["phase"] == "completed", op_b
            detail_a = ledger_a.operation_detail(op_a["operation_id"])
            detail_b = ledger_b.operation_detail(op_b["operation_id"])
            assert detail_a["relation_state"] == "complete"
            assert detail_a.get("relation_error") == "THIRD_POINT"
            assert detail_b["relation_state"] == "complete"
            assert detail_b.get("relation_error") == "THIRD_POINT"
            # Neither side established a wrong base while third point existed.
            facts_a = ledger_a.scope_facts("webdav", target_a, config_a)
            facts_b = ledger_b.scope_facts("webdav", target_b, config_b)
            assert facts_a["base"]["snapshot_id"] == root_sid
            assert facts_b["base"]["snapshot_id"] == root_sid
            assert facts_a["inherited_point"]["snapshot_id"] == root_sid
            assert facts_b["inherited_point"]["snapshot_id"] == root_sid
            # Both explicitly verify the complete set: divergence is returned
            # and neither operation is stuck in pending_operation.
            verify_a = host_a.verify_webdav_remote_package(None, password=None)
            verify_b = host_b.verify_webdav_remote_package(None, password=None)
            assert verify_a["verified"] is True
            assert verify_b["verified"] is True
            assert verify_a["check"]["classification"] == "needs_wd3", verify_a["check"]
            assert verify_b["check"]["classification"] == "needs_wd3", verify_b["check"]
            assert verify_a["check"]["reason"] in {
                "MULTIPLE_BRANCHES",
                "BOTH_MODIFIED",
            }
            assert verify_b["check"]["reason"] in {
                "MULTIPLE_BRANCHES",
                "BOTH_MODIFIED",
            }
            assert not any(
                op.get("state") == "pending_in_flight"
                for op in (
                    host_a.reconcile_webdav_pending_operation(op_a["operation_id"]),
                    host_b.reconcile_webdav_pending_operation(op_b["operation_id"]),
                )
            )
            facts_a = ledger_a.scope_facts("webdav", target_a, config_a)
            facts_b = ledger_b.scope_facts("webdav", target_b, config_b)
            # Explicit full verify advanced only inherited to each own point.
            assert facts_a["inherited_point"]["snapshot_id"] == detail_a[
                "snapshot_id"
            ]
            assert facts_b["inherited_point"]["snapshot_id"] == detail_b[
                "snapshot_id"
            ]
            # A can actually handle divergence: continue local from actual point.
            edit_local(device_a, "A 续本机")
            protect_a = tmp_path / "device-a" / "continue.kgmbackup"
            choice_a = host_a.perform_webdav_choice(
                "continue_local", protection_path=protect_a
            )
            assert choice_a["check"]["classification"] == "safe_same_source", (
                choice_a["check"]
            )
            assert choice_a["source"] == {
                "state": "parent",
                "parent_snapshot_id": detail_a["snapshot_id"],
                "parent_package_sha256": detail_a["package_sha256"],
            }
            op_a2 = wait_op(
                host_a,
                host_a.start_webdav_backup(
                    request_id="a-child2",
                    password=None,
                    explicit_plaintext=True,
                ),
            )
            assert op_a2["phase"] == "completed", op_a2
            new_name = op_a2["_webdav_version"]
            parsed = relations.parse_descriptor(
                (collection(state) / (new_name + ".continuity.json")).read_bytes(),
                expected_package_name=new_name,
            )
            assert [
                (p.snapshot_id, p.package_sha256) for p in parsed.parents
            ] == [(detail_a["snapshot_id"], detail_a["package_sha256"])]
            # B can also make a real choice on the still-diverged set.
            protect_b = tmp_path / "device-b" / "keep.kgmbackup"
            choice_b = host_b.perform_webdav_choice(
                "keep_both", protection_path=protect_b
            )
            assert choice_b["choice"] == "keep_both"
            assert protect_b.is_file()
        finally:
            for device in (device_a, device_b):
                device["host"].retire()
                device["runtime"].dispose()
