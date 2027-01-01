"""LC maintenance-host legacy restore regressions (local + loopback TLS).

The host tests consume the same dynamically generated O/V fixtures as
``backend/tests/local/test_backup_cross_revision.py``.  The fixture generator
never runs from this pytest process; see that file's module docstring for the
clean-checkout export, isolated-generation and guarded-pytest replay steps.

Positive assertions are kept intact: cross-head O legacy chains must reach
``preview`` (before the LC fix they fail with ``BACKUP_DELTA_INVALID``); V
same-head chains and independent complete points must pass preview, cancel,
confirmation, reopen and cold-open checks.  Existing product files and test
fixtures are read-only.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from tests.local.test_backup_cross_revision import (
    IDENTITY_TABLES,
    PROMPT_TABLES,
    TODO_FIRST,
    TODO_SECOND,
    assert_independent_upgraded_continuity,
    assert_resource_inventory,
    compare_proofs,
    install_memory_dpapi,
    load_fixture,
    proof_at_base,
    restore_confirm,
    runtime_proof,
    sha256_file,
    todo_titles,
)

HEAD_NAME = "kgm-backup-20261221T080000Z-" + "b" * 32 + ".kgmbackup"


def _tree_state(roots: list[Path]) -> list[list]:
    entries = []
    for root in roots:
        if root.is_file():
            entries.append([str(root), root.stat().st_size, sha256_file(root)])
            continue
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.name != ".app-runtime.lock":
                entries.append([str(path), path.stat().st_size, sha256_file(path)])
    return entries


def _seed_target(base: Path):
    from app.local import todo_repository as tr  # noqa: PLC0415
    from app.local import todo_service as ts  # noqa: PLC0415
    from app.local.runtime import LocalRuntime  # noqa: PLC0415
    from tests.local import backup_fixture_support as fx  # noqa: PLC0415

    data_dir = base / "data"
    credential_root = base / "credentials"
    data_dir.mkdir(parents=True)
    runtime = LocalRuntime(data_dir, credential_root=credential_root)
    runtime.prepare()
    runtime.launch_id = uuid.uuid4().hex
    seeded = fx.seed_existing_runtime(runtime)
    with runtime.session() as session:
        ts.create_todo(
            tr.SqlTodoRepository(session, seeded.profile_id),
            request_id=uuid.uuid4().hex,
            title="LC-host-active-todo",
            due_date="2026-09-20",
        )
    return runtime


def _active_snapshot(runtime) -> dict:
    return {
        "proof": runtime_proof(runtime),
        "tree": _tree_state([runtime.data_dir, runtime.credential_root]),
    }


class _Hooks:
    pass


def _build_host(
    runtime,
    *,
    endpoint=None,
    state=None,
    cert: Path | None = None,
    port: int | None = None,
    work_root: Path,
    schedule_cred: Path,
):
    from app.local import backup_incremental as bi  # noqa: PLC0415
    from app.local.backup_snapshot import SnapshotService  # noqa: PLC0415
    from app.local.restore_service import RestoreCore  # noqa: PLC0415
    from app.local.restore_types import MaintenanceHooks  # noqa: PLC0415
    import backup_chain as bc  # noqa: PLC0415
    import maintenance_host as mh  # noqa: PLC0415
    import test_webdav_backup as dav  # noqa: PLC0415

    class Hooks(MaintenanceHooks):
        def wait_host_idle(self, cancel: threading.Event) -> bool:
            return not cancel.is_set()

        def stop_transport(self) -> bool:
            return True

    class SyntheticEndpointStore:
        def __init__(self, value):
            self._value = value

        def load(self):
            return self._value

        def status(self):
            return {
                "configured": True,
                "url": self._value.url,
                "username": self._value.username,
                "password_available": True,
            }

    def client_factory(actual):
        assert actual.url == endpoint.url
        assert actual.username == endpoint.username
        return dav.make_client(state, cert, port)

    return mh.MaintenanceHost(
        backup_service=SnapshotService(
            runtime,
            app_version="lc-host-test",
            source_identity={"lc_test": "host"},
        ),
        restore_core=RestoreCore(
            runtime,
            app_version="lc-host-test",
            source_identity={"lc_test": "host"},
        ),
        hooks=Hooks(),
        webdav_store=SyntheticEndpointStore(endpoint) if endpoint is not None else None,
        webdav_client_factory=client_factory if endpoint is not None else None,
        webdav_work_root=work_root,
        schedule_store=bc.ScheduleStore(schedule_cred),
        incremental_module=bi,
    )


def _wait_host(host, request_id: str, phases: set[str], timeout: float = 90.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            last = result["status"]
            if last["phase"] in phases:
                return last
        time.sleep(0.02)
    raise AssertionError(f"host operation {request_id} did not reach {phases}: {last}")


def _start_verify(host, selection_id: str) -> tuple[dict, dict]:
    ref = host.start_restore_verify(
        request_id=uuid.uuid4().hex,
        selection_id=selection_id,
        password=None,
    )
    status = _wait_host(host, ref["request_id"], {"preview", "error"})
    return ref, status


def _copy_chain(fixture: dict, folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    parent = folder / fixture["manifest"]["parent_name"]
    head = folder / HEAD_NAME
    shutil.copyfile(fixture["B0"], parent)
    shutil.copyfile(fixture["D1"], head)
    return parent, head


def _assert_group_preserved(
    restored_proof: dict,
    old_proof: dict,
    *,
    allow_upgraded_identity: bool = False,
) -> None:
    comparison = compare_proofs(restored_proof, old_proof)
    assert comparison["table_sets_equal"] is True
    assert comparison["row_diffs"] == []
    if allow_upgraded_identity:
        # Independent old-archive upgrades: only the explicitly checked
        # continuity table may differ (different random F, N=0); same-head
        # and protected-group comparisons below use the strict path.
        assert comparison["masked_diffs"] == ["local_continuity_state"]
        assert set(comparison["raw_diffs"]) <= (
            PROMPT_TABLES | IDENTITY_TABLES
        )
        assert "local_continuity_state" in comparison["raw_diffs"]
        assert_independent_upgraded_continuity(
            restored_proof, old_proof
        )
    else:
        assert comparison["masked_diffs"] == []
        assert set(comparison["raw_diffs"]) <= PROMPT_TABLES
    assert comparison["resources_equal"] is True
    assert comparison["head_equal"] is True


def _assert_restored_matches_fixture(
    cold_proof: dict,
    reference_proof: dict,
    fixture: dict,
    cold_todos: list[str],
) -> None:
    _assert_group_preserved(
        cold_proof, reference_proof, allow_upgraded_identity=True
    )
    assert_resource_inventory(cold_proof, fixture["manifest"]["manifests"]["B1"])
    assert_resource_inventory(reference_proof, fixture["manifest"]["manifests"]["B1"])
    assert cold_todos == sorted([TODO_FIRST, TODO_SECOND])


def _confirm_and_verify_restore(
    host,
    ref: dict,
    status: dict,
    *,
    runtime,
    target_base: Path,
    reference_proof: dict,
    old_proof: dict,
    old_todo: str,
    fixture: dict,
    tmp_path: Path,
    tag: str,
) -> tuple[dict, Path]:
    assert status.get("phase") == "preview", {
        "phase": status.get("phase"),
        "error": status.get("error"),
    }
    confirm_ref = host.confirm_restore(
        request_id=uuid.uuid4().hex,
        operation_id=ref["operation_id"],
        generation=ref["generation"],
        confirmation_token=status["preview"]["preview_id"],
    )
    final = _wait_host(host, confirm_ref["request_id"], {"completed", "error"})
    assert final.get("phase") == "completed", final
    assert final.get("reopened") is True
    host.retire()
    runtime.dispose()
    protection_files = sorted(
        target_base.rglob("pre-restore.kgmbackup"),
        key=lambda path: (path.stat().st_mtime_ns, str(path)),
    )
    assert protection_files, "old group protection package was not retained"
    protection = protection_files[-1]
    assert protection.is_file() and protection.stat().st_size > 0
    from app.local import migrate as mi  # noqa: PLC0415

    old_base = tmp_path / f"{tag}_old_group_restore"
    old_proof_restored, _old_protection = restore_confirm(
        protection,
        old_base,
        fixture_head=mi.head_revision(),
        app_version=f"{tag}-old-group",
    )
    _assert_group_preserved(old_proof_restored, old_proof)
    assert old_todo in todo_titles(old_base / "data" / "kindergarten.db")
    cold_proof, cold_todos = proof_at_base(target_base)
    _assert_restored_matches_fixture(cold_proof, reference_proof, fixture, cold_todos)
    return final, protection


def test_local_cross_head_legacy_incremental_previews(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    fixture = load_fixture("O")
    input_hashes = {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")}
    runtime = _seed_target(tmp_path / "target")
    before = _active_snapshot(runtime)
    host = _build_host(
        runtime,
        work_root=tmp_path / "hostwork",
        schedule_cred=tmp_path / "schedule_cred",
    )
    try:
        _parent, head = _copy_chain(fixture, tmp_path / "local_chain")
        selection = host.register_selection(head, head.name, False)
        ref, status = _start_verify(host, selection["selection_id"])
        # Positive legacy-chain contract: S before the LC fix fails here with
        # BACKUP_DELTA_INVALID instead of entering preview.
        assert status.get("phase") == "preview", {
            "phase": status.get("phase"),
            "error": status.get("error"),
        }
        cancelled = host.cancel(
            {
                "operation_id": ref["operation_id"],
                "generation": ref["generation"],
            }
        )
        assert cancelled.get("accepted") is True
        assert _active_snapshot(runtime) == before
        reference_proof, reference_protection = restore_confirm(
            fixture["B1"],
            tmp_path / "reference_o_b1",
            fixture_head=fixture["manifest"]["head"],
            app_version="lc-host-o-local-reference",
        )
        # Re-select after cancel, confirm the rebuilt cross-head point, verify
        # old-group protection, reopen, cold-open and compare with direct B1.
        reselected = host.register_selection(head, head.name, False)
        ref2, status2 = _start_verify(host, reselected["selection_id"])
        final, protection = _confirm_and_verify_restore(
            host,
            ref2,
            status2,
            runtime=runtime,
            target_base=tmp_path / "target",
            reference_proof=reference_proof,
            old_proof=before["proof"],
            old_todo="LC-host-active-todo",
            fixture=fixture,
            tmp_path=tmp_path,
            tag="o_local",
        )
        assert final.get("reopened") is True
        assert protection.is_file() and reference_protection.is_file()
        assert {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")} == input_hashes
    finally:
        try:
            host.retire()
        except Exception:
            pass
        try:
            runtime.dispose()
        except Exception:
            pass


def test_loopback_tls_cross_head_legacy_incremental_previews(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    import test_webdav_backup as dav  # noqa: PLC0415
    from webdav_credentials import WebdavEndpoint  # noqa: PLC0415

    fixture = load_fixture("O")
    input_hashes = {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")}
    runtime = _seed_target(tmp_path / "target")
    before = _active_snapshot(runtime)
    try:
        server_dir = tmp_path / "dav_server"
        server_dir.mkdir()
        with dav.running_server(server_dir) as (state, cert, port):
            endpoint = WebdavEndpoint(
                url=f"https://127.0.0.1:{port}/dav/",
                username=state.username,
                password=state.password,
            )
            host = _build_host(
                runtime,
                endpoint=endpoint,
                state=state,
                cert=cert,
                port=port,
                work_root=tmp_path / "hostwork",
                schedule_cred=tmp_path / "schedule_cred",
            )
            try:
                dav_root = state.root / "dav"
                dav_root.mkdir(parents=True, exist_ok=True)
                _parent, head = _copy_chain(fixture, dav_root)
                remote_before = _tree_state([state.root])
                request_index = len(state.requests)
                listing = host.webdav_list_versions()
                names = [item["name"] for item in listing["versions"]]
                assert head.name in names and fixture["manifest"]["parent_name"] in names
                downloaded = host.start_webdav_download(
                    request_id=uuid.uuid4().hex,
                    version_name=head.name,
                    endpoint_fingerprint=listing["endpoint_fingerprint"],
                )
                download_status = _wait_host(
                    host, downloaded["request_id"], {"downloaded", "error"}
                )
                assert download_status.get("phase") == "downloaded", download_status
                selection = download_status["selection"]
                ref, status = _start_verify(host, selection["selection_id"])
                # Positive legacy-chain contract: S before the LC fix fails
                # here before preview with BACKUP_DELTA_INVALID.
                assert status.get("phase") == "preview", {
                    "phase": status.get("phase"),
                    "error": status.get("error"),
                }
                cancelled = host.cancel(
                    {
                        "operation_id": ref["operation_id"],
                        "generation": ref["generation"],
                    }
                )
                assert cancelled.get("accepted") is True
                methods = [item["method"] for item in state.requests[request_index:]]
                assert not any(
                    method in {"PUT", "MOVE", "DELETE", "MKCOL"} for method in methods
                ), methods
                assert _tree_state([state.root]) == remote_before
                assert _active_snapshot(runtime) == before
                reference_proof, reference_protection = restore_confirm(
                    fixture["B1"],
                    tmp_path / "reference_o_b1",
                    fixture_head=fixture["manifest"]["head"],
                    app_version="lc-host-o-dav-reference",
                )
                listing2 = host.webdav_list_versions()
                again = host.start_webdav_download(
                    request_id=uuid.uuid4().hex,
                    version_name=head.name,
                    endpoint_fingerprint=listing2["endpoint_fingerprint"],
                )
                again_status = _wait_host(
                    host, again["request_id"], {"downloaded", "error"}
                )
                assert again_status.get("phase") == "downloaded", again_status
                selection2 = again_status["selection"]
                ref2, status2 = _start_verify(host, selection2["selection_id"])
                final, protection = _confirm_and_verify_restore(
                    host,
                    ref2,
                    status2,
                    runtime=runtime,
                    target_base=tmp_path / "target",
                    reference_proof=reference_proof,
                    old_proof=before["proof"],
                    old_todo="LC-host-active-todo",
                    fixture=fixture,
                    tmp_path=tmp_path,
                    tag="o_dav",
                )
                assert final.get("reopened") is True
                assert protection.is_file() and reference_protection.is_file()
                methods_all = [item["method"] for item in state.requests[request_index:]]
                assert not any(
                    method in {"PUT", "MOVE", "DELETE", "MKCOL"} for method in methods_all
                ), methods_all
                assert _tree_state([state.root]) == remote_before
                assert {
                    key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")
                } == input_hashes
            finally:
                try:
                    host.retire()
                except Exception:
                    pass
    finally:
        try:
            runtime.dispose()
        except Exception:
            pass


def test_local_same_head_incremental_preview_cancel_preserves_group(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    fixture = load_fixture("V")
    input_hashes = {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")}
    runtime = _seed_target(tmp_path / "target")
    before = _active_snapshot(runtime)
    host = _build_host(
        runtime,
        work_root=tmp_path / "hostwork",
        schedule_cred=tmp_path / "schedule_cred",
    )
    try:
        _parent, head = _copy_chain(fixture, tmp_path / "local_chain")
        chain_before = _tree_state([tmp_path / "local_chain"])
        selection = host.register_selection(head, head.name, False)
        ref, status = _start_verify(host, selection["selection_id"])
        assert status.get("phase") == "preview", status
        assert status["preview"]["profile_present"] is True
        cancelled = host.cancel(
            {
                "operation_id": ref["operation_id"],
                "generation": ref["generation"],
            }
        )
        assert cancelled.get("accepted") is True
        assert _active_snapshot(runtime) == before
        assert _tree_state([tmp_path / "local_chain"]) == chain_before
        assert {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")} == input_hashes
    finally:
        host.retire()
        runtime.dispose()


def test_loopback_tls_same_head_confirm_reopen_cold_open(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    import test_webdav_backup as dav  # noqa: PLC0415
    from webdav_credentials import WebdavEndpoint  # noqa: PLC0415

    fixture = load_fixture("V")
    input_hashes = {key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")}
    reference_proof, reference_protection = restore_confirm(
        fixture["B1"],
        tmp_path / "reference_v_b1",
        fixture_head=fixture["manifest"]["head"],
        app_version="lc-host-reference-v",
    )
    runtime = _seed_target(tmp_path / "target")
    target_base = tmp_path / "target"
    active_before = _active_snapshot(runtime)
    try:
        server_dir = tmp_path / "dav_server"
        server_dir.mkdir()
        with dav.running_server(server_dir) as (state, cert, port):
            endpoint = WebdavEndpoint(
                url=f"https://127.0.0.1:{port}/dav/",
                username=state.username,
                password=state.password,
            )
            host = _build_host(
                runtime,
                endpoint=endpoint,
                state=state,
                cert=cert,
                port=port,
                work_root=tmp_path / "hostwork",
                schedule_cred=tmp_path / "schedule_cred",
            )
            try:
                dav_root = state.root / "dav"
                dav_root.mkdir(parents=True, exist_ok=True)
                _parent, head = _copy_chain(fixture, dav_root)
                remote_before = _tree_state([state.root])
                request_index = len(state.requests)
                listing = host.webdav_list_versions()
                assert head.name in [item["name"] for item in listing["versions"]]
                downloaded = host.start_webdav_download(
                    request_id=uuid.uuid4().hex,
                    version_name=head.name,
                    endpoint_fingerprint=listing["endpoint_fingerprint"],
                )
                download_status = _wait_host(
                    host, downloaded["request_id"], {"downloaded", "error"}
                )
                assert download_status.get("phase") == "downloaded", download_status
                selection = download_status["selection"]
                ref, status = _start_verify(host, selection["selection_id"])
                final, protection = _confirm_and_verify_restore(
                    host,
                    ref,
                    status,
                    runtime=runtime,
                    target_base=target_base,
                    reference_proof=reference_proof,
                    old_proof=active_before["proof"],
                    old_todo="LC-host-active-todo",
                    fixture=fixture,
                    tmp_path=tmp_path,
                    tag="v_same_head",
                )
                assert final.get("reopened") is True
                assert protection.is_file() and reference_protection.is_file()
                methods = [item["method"] for item in state.requests[request_index:]]
                assert not any(
                    method in {"PUT", "MOVE", "DELETE", "MKCOL"} for method in methods
                ), methods
                assert _tree_state([state.root]) == remote_before
                assert {
                    key: sha256_file(fixture[key]) for key in ("B0", "D1", "B1")
                } == input_hashes
            finally:
                try:
                    host.retire()
                except Exception:
                    pass
    finally:
        try:
            runtime.dispose()
        except Exception:
            pass


def test_local_full_point_preview_confirm_reopen_cold_open(tmp_path, monkeypatch):
    install_memory_dpapi(monkeypatch)
    fixture = load_fixture("O")
    before = sha256_file(fixture["B1"])
    reference_proof, reference_protection = restore_confirm(
        fixture["B1"],
        tmp_path / "reference_o_b1",
        fixture_head=fixture["manifest"]["head"],
        app_version="lc-host-reference-o",
    )
    runtime = _seed_target(tmp_path / "target")
    target_base = tmp_path / "target"
    active_before = _active_snapshot(runtime)
    host = _build_host(
        runtime,
        work_root=tmp_path / "hostwork",
        schedule_cred=tmp_path / "schedule_cred",
    )
    try:
        selection = host.register_selection(fixture["B1"], fixture["B1"].name, False)
        ref, status = _start_verify(host, selection["selection_id"])
        final, protection = _confirm_and_verify_restore(
            host,
            ref,
            status,
            runtime=runtime,
            target_base=target_base,
            reference_proof=reference_proof,
            old_proof=active_before["proof"],
            old_todo="LC-host-active-todo",
            fixture=fixture,
            tmp_path=tmp_path,
            tag="o_full_point",
        )
        assert final.get("reopened") is True
        assert protection.is_file() and reference_protection.is_file()
        assert sha256_file(fixture["B1"]) == before
    finally:
        try:
            host.retire()
        except Exception:
            pass
        try:
            runtime.dispose()
        except Exception:
            pass


def test_lc_remote_parent_window_and_retired_preview(tmp_path, monkeypatch):
    import test_webdav_backup as dav
    from webdav_backup import MAX_LIST_VERSIONS
    from webdav_credentials import WebdavEndpoint

    install_memory_dpapi(monkeypatch)
    fixture = load_fixture("O")
    runtime = _seed_target(tmp_path / "active")
    before = _active_snapshot(runtime)
    server = tmp_path / "server"
    server.mkdir()
    with dav.running_server(server) as (state, cert, port):
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/", username=state.username, password=state.password,
        )
        host = _build_host(
            runtime, endpoint=endpoint, state=state, cert=cert, port=port,
            work_root=tmp_path / "work", schedule_cred=tmp_path / "schedule",
        )
        try:
            folder = state.root / "dav"
            parent, head = _copy_chain(fixture, folder)
            fillers = [
                folder / f"kgm-backup-20261220T090000Z-{n:032x}.kgmbackup"
                for n in range(MAX_LIST_VERSIONS - 1)
            ]
            for filler in fillers:
                filler.write_bytes(b"not selected")

            def download():
                listing = host.webdav_list_versions()
                names = [item["name"] for item in listing["versions"]]
                assert len(names) == MAX_LIST_VERSIONS
                task = host.start_webdav_download(
                    request_id=uuid.uuid4().hex, version_name=head.name,
                    endpoint_fingerprint=listing["endpoint_fingerprint"],
                )
                status = _wait_host(host, task["request_id"], {"downloaded", "error"})
                assert status["phase"] == "downloaded"
                return names, status["selection"]["selection_id"]

            names, selection = download()
            assert parent.name not in names
            _, status = _start_verify(host, selection)
            assert status["phase"] == "error"
            assert "当前列表无法核齐前序备份" in status["error"]["message"]

            fillers[-1].unlink()
            names, selection = download()
            assert names[-1] == parent.name
            downloaded = host._selections[selection]
            shutil.copyfile(fixture["B1"], downloaded)
            _, status = _start_verify(host, selection)
            assert status["error"]["code"] == "RESTORE_PACKAGE_CHANGED"

            _, selection = download()
            downloaded = host._selections[selection]
            ref, status = _start_verify(host, selection)
            assert status["phase"] == "preview"
            staged = host._ops[ref["operation_id"]]["_staged_package"]
            host.retire()
            assert not staged.exists() and not downloaded.exists()
            assert not host._remote_selections and not host._managed_selections
            assert _active_snapshot(runtime) == before
            assert sha256_file(parent) == sha256_file(fixture["B0"])
            assert sha256_file(head) == sha256_file(fixture["D1"])
        finally:
            host.retire()
            runtime.dispose()


def test_lc_manual_and_scheduled_full_points_restore_independently(tmp_path, monkeypatch):
    import backup_chain as bc
    from app.local import backup_incremental as bi

    install_memory_dpapi(monkeypatch)
    runtime = _seed_target(tmp_path / "source")
    folder = tmp_path / "backups"
    folder.mkdir()
    schedule = tmp_path / "schedule"
    host = _build_host(runtime, work_root=tmp_path / "work", schedule_cred=schedule)
    try:
        manual = folder / HEAD_NAME
        target = host.register_target(manual, manual.name)
        ref = host.start_backup(
            request_id=uuid.uuid4().hex, target_id=target["target_id"], password=None,
            explicit_plaintext=True, backup_mode="incremental",
        )
        assert _wait_host(host, ref["request_id"], {"completed", "error"})["phase"] == "completed"
        folder_id = host.register_schedule_folder(folder, folder.name)["folder_id"]
        host.set_backup_schedule({
            "enabled": True, "destination": "local", "folder_id": folder_id,
            "interval_hours": 24, "encrypted": False, "explicit_plaintext": True,
        })
        assert host._run_schedule_tick() == {"mode": "full", "reason": "first"}
        store = bc.ScheduleStore(schedule)
        deadline = time.monotonic() + 90
        while not store.load().last_success_name and time.monotonic() < deadline:
            time.sleep(0.05)
        record = store.load()
        assert record.last_success_name and record.interval_hours == 24
        scheduled = folder / record.last_success_name
        assert scheduled != manual and set(folder.glob("*.kgmbackup")) == {manual, scheduled}
        assert host._run_schedule_tick() is None
        source = runtime_proof(runtime)
        for key, package in (("manual", manual), ("scheduled", scheduled)):
            copy = tmp_path / key / package.name
            copy.parent.mkdir()
            shutil.copyfile(package, copy)
            assert bi.inspect_incremental(copy) is None
            proof, protection = restore_confirm(
                copy, tmp_path / f"read-{key}", fixture_head=source["head"], app_version="LC14",
            )
            assert proof == source and protection.is_file()
            assert sha256_file(copy) == sha256_file(package)
        assert store.load().as_record() == record.as_record()
    finally:
        host.retire()
        runtime.dispose()
