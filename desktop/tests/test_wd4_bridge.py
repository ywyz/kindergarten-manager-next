"""WD4 G2-B restricted bridge and real host loopback tests (synthetic only)."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

import continuity_store as cs
import d1_host_api
import maintenance_host as mh
from test_wd3_host import _target_config, edit_local, real_host, wait_check
from test_wd3_webdav import collection, package_name, sid


class _FakeWindow:
    def create_file_dialog(self, *args, **kwargs):
        return None


def _make_api(ctx, *, bind=True):
    api = d1_host_api.D1HostApi(
        launch_token="wd4-synthetic",
        window_getter=lambda: _FakeWindow(),
        maintenance_host=ctx["host"],
    )
    ticket = api.get_bootstrap()["page_ticket"] if bind else None
    if bind:
        ready = api.page_ready(
            {
                "bridge_protocol": d1_host_api.BRIDGE_PROTOCOL,
                "page_ticket": ticket,
            }
        )
        assert ready["accepted"] is True
    return api, ticket


def _rebind(api):
    ticket = api.get_bootstrap()["page_ticket"]
    ready = api.page_ready(
        {
            "bridge_protocol": d1_host_api.BRIDGE_PROTOCOL,
            "page_ticket": ticket,
        }
    )
    assert ready["accepted"] is True
    return ticket


def _scope_facts(ctx):
    target, config = _target_config(ctx["host"])
    return ctx["ledger"].scope_facts("webdav", target, config)


def _sentinel_values(ctx):
    endpoint = ctx["store"].load()
    state = ctx["ledger"].load()
    return [
        endpoint.url,
        endpoint.username,
        endpoint.password,
        target_key_value(ctx, endpoint),
        state["device_id"],
        state["generation"],
        str(ctx["tmp_path"]),
        str(ctx["ledger"].path),
    ]


def target_key_value(ctx, endpoint):
    return cs.target_key("webdav", endpoint.url, endpoint.username)


def test_status_is_sanitized_and_manual_check_is_nonblocking_read_only(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        api, ticket = _make_api(ctx)
        status = api.get_backup_workbench_status()
        assert status["available"] is True
        assert status["main_status"] in {
            "no_trusted_base",
            "unconfigured",
            "relation_unknown",
        }
        actions = status["actions"]
        assert actions["manual_check"]["available"] is True
        consent_action = actions["target_consent"]
        assert consent_action["available"] is True
        assert isinstance(consent_action["binding"], str)
        assert len(consent_action["binding"]) >= 16
        assert actions["empty_target_root"] == {
            "available": False,
            "binding": None,
        }
        rendered = json.dumps(status, ensure_ascii=False)
        for sentinel in _sentinel_values(ctx):
            assert sentinel not in rendered
        for forbidden in (
            "target",
            "config_generation",
            "device_id",
            "generation",
            "alias",
            "url",
            "username",
            "password",
            "path",
            "account",
        ):
            assert forbidden not in status
        # Raw WD3 dictionaries never cross the bridge.
        assert "branches" not in status
        assert "decision" not in status
        assert "seen_branches" not in status

        state = ctx["state"]
        state.requests.clear()
        gate = threading.Event()
        entered = threading.Event()
        real_record = state.record

        def blocking_record(method, path, headers):
            item = real_record(method, path, headers)
            if method == "PROPFIND" and not entered.is_set():
                entered.set()
                assert gate.wait(10.0)
            return item

        state.record = blocking_record
        try:
            start = time.monotonic()
            checked = api.start_backup_workbench_check(
                {"url": "https://raw.invalid/", "path": "C:/secret"}
            )
            elapsed = time.monotonic() - start
            assert elapsed < 1.0
            assert checked["ok"] is True
            assert checked["accepted"] is True
            assert isinstance(checked["check_id"], str) and checked["check_id"]
            assert entered.wait(10.0)
            start_status = time.monotonic()
            during = api.get_backup_workbench_status()
            assert time.monotonic() - start_status < 1.0
            assert during["last_check_state"] in {"checking", "pending"}
            gate.set()
            done = wait_check(ctx["host"])
            assert done["state"] in {"blocked", "error", "complete"}
        finally:
            gate.set()
            state.record = real_record
        methods = [item["method"] for item in state.requests]
        assert set(methods) <= {"PROPFIND"}
        assert not any(
            item["method"] in {"PUT", "MOVE", "DELETE", "MKCOL"}
            for item in state.requests
        )
        assert not any(
            item["method"] == "GET"
            and str(item["path"]).endswith(".kgmbackup")
            for item in state.requests
        )
        assert ctx["ledger"].load()["plan_success"] is None
        after = api.get_backup_workbench_status()
        assert after["check_id"] == done["check_id"]
        assert checked["check_id"] == done["check_id"]


def test_unsaved_sync_is_strict_bool_and_rejects_late_or_old_page_false(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        api, ticket = _make_api(ctx)
        host = ctx["host"]
        assert host._unsaved_input is False
        invalid_payloads = [
            {"seq": 1, "unsaved_input": 1, "page_ticket": ticket},
            {"seq": 1, "unsaved_input": "true", "page_ticket": ticket},
            {"seq": 1, "unsaved_input": None, "page_ticket": ticket},
            {"seq": 1, "unsaved_input": True},
            {"seq": True, "unsaved_input": True, "page_ticket": ticket},
            {"seq": 0, "unsaved_input": True, "page_ticket": ticket},
            {"seq": -1, "unsaved_input": True, "page_ticket": ticket},
            {"seq": 1, "unsaved_input": True, "page_ticket": "wrong"},
            {
                "seq": 1,
                "unsaved_input": True,
                "page_ticket": ticket,
                "url": "https://raw.invalid/",
            },
        ]
        for payload in invalid_payloads:
            result = api.set_backup_workbench_unsaved_input(payload)
            assert result["ok"] is False
            assert host._unsaved_input is False
        assert api.get_backup_workbench_status()["has_unsaved_input"] is False

        accepted = api.set_backup_workbench_unsaved_input(
            {"seq": 1, "unsaved_input": True, "page_ticket": ticket}
        )
        assert accepted["ok"] is True
        assert accepted["accepted"] is True
        assert accepted["unsaved_input"] is True
        assert host._unsaved_input is True
        assert api.get_backup_workbench_status()["has_unsaved_input"] is True

        missing_ticket = api.set_backup_workbench_unsaved_input(
            {"seq": 2, "unsaved_input": False}
        )
        assert missing_ticket["ok"] is False
        assert host._unsaved_input is True
        stale = api.set_backup_workbench_unsaved_input(
            {"seq": 1, "unsaved_input": False, "page_ticket": ticket}
        )
        assert stale["ok"] is False
        assert stale["accepted"] is False
        assert stale["error"]["code"] == "STALE_UNSAVED_SEQUENCE"
        assert host._unsaved_input is True
        zero = api.set_backup_workbench_unsaved_input(
            {"seq": 0, "unsaved_input": False, "page_ticket": ticket}
        )
        assert zero["ok"] is False
        assert host._unsaved_input is True
        cleared = api.set_backup_workbench_unsaved_input(
            {"seq": 2, "unsaved_input": False, "page_ticket": ticket}
        )
        assert cleared["ok"] is True
        assert host._unsaved_input is False
        duplicate = api.set_backup_workbench_unsaved_input(
            {"seq": 2, "unsaved_input": False, "page_ticket": ticket}
        )
        assert duplicate["ok"] is False
        assert duplicate["error"]["code"] == "STALE_UNSAVED_SEQUENCE"

        # A new page gets a fresh ticket/sequence; old page calls cannot
        # clear the new page's unsaved state even with a higher sequence.
        ticket2 = _rebind(api)
        new_true = api.set_backup_workbench_unsaved_input(
            {"seq": 1, "unsaved_input": True, "page_ticket": ticket2}
        )
        assert new_true["ok"] is True
        assert host._unsaved_input is True
        for old_payload in (
            {"seq": 99, "unsaved_input": False, "page_ticket": ticket},
            {"seq": 99, "unsaved_input": False},
        ):
            old = api.set_backup_workbench_unsaved_input(old_payload)
            assert old["ok"] is False
            assert host._unsaved_input is True
        new_false = api.set_backup_workbench_unsaved_input(
            {"seq": 2, "unsaved_input": False, "page_ticket": ticket2}
        )
        assert new_false["ok"] is True
        assert host._unsaved_input is False
        rendered = json.dumps(
            [accepted, cleared, new_false], ensure_ascii=False
        )
        for sentinel in _sentinel_values(ctx):
            assert sentinel not in rendered


def test_consent_and_empty_root_are_independent_one_time_and_race_safe(
    tmp_path,
):
    with real_host(tmp_path) as ctx:
        api, ticket = _make_api(ctx)
        ledger = ctx["ledger"]
        ledger_before = ledger.path.read_bytes()
        status = api.get_backup_workbench_status()
        binding = status["actions"]["target_consent"]["binding"]
        assert status["actions"]["empty_target_root"]["available"] is False

        for bad_payload in (
            None,
            {},
            {"confirmed": 1, "binding": binding},
            {"confirmed": "true", "binding": binding},
            {"confirmed": True, "binding": "forged-token"},
            {"confirmed": True, "binding": binding, "url": "https://raw.invalid/"},
            {"confirmed": True, "binding": binding, "target": "raw"},
        ):
            bad = api.confirm_backup_workbench_target_consent(bad_payload)
            assert bad["ok"] is False
            assert ledger.path.read_bytes() == ledger_before

        # Concurrent duplicate confirmation: exactly one consumes the token.
        barrier = threading.Barrier(2)
        results = []

        def confirm_once():
            barrier.wait(5.0)
            results.append(
                api.confirm_backup_workbench_target_consent(
                    {"confirmed": True, "binding": binding}
                )
            )

        threads = [threading.Thread(target=confirm_once) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert sum(1 for item in results if item.get("ok") is True) == 1
        failures = [item for item in results if item.get("ok") is not True]
        assert failures and failures[0]["error"]["code"] == (
            "WORKBENCH_CONFIRMATION_INVALID"
        )
        replay = api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": binding}
        )
        assert replay["ok"] is False
        assert replay["error"]["code"] == "WORKBENCH_CONFIRMATION_INVALID"
        facts = _scope_facts(ctx)
        assert facts["target_consent"]["consented"] is True
        assert not facts["target_consent"].get("empty_root_confirmed")

        checked = wait_check(ctx["host"])
        assert checked["classification"] in {"needs_wd3", "blocked"}
        status2 = api.get_backup_workbench_status()
        assert status2["consented"] is True
        assert status2["empty_root_confirmed"] is False
        assert status2["actions"]["target_consent"] == {
            "available": False,
            "binding": None,
        }
        empty_action = status2["actions"]["empty_target_root"]
        assert empty_action["available"] is True
        old_empty_binding = empty_action["binding"]
        assert isinstance(old_empty_binding, str)

        # Another check replaces the check id; the old empty-root binding is
        # stale and must not mutate the ledger.
        forced = api.start_backup_workbench_check()
        assert forced["ok"] is True
        stale = api.confirm_backup_workbench_empty_target_root(
            {"confirmed": True, "binding": old_empty_binding}
        )
        assert stale["ok"] is False
        assert stale["error"]["code"] == "WORKBENCH_CONFIRMATION_INVALID"
        assert not _scope_facts(ctx)["target_consent"].get(
            "empty_root_confirmed"
        )
        wait_check(ctx["host"])
        status3 = api.get_backup_workbench_status()
        empty_binding = status3["actions"]["empty_target_root"]["binding"]
        assert isinstance(empty_binding, str)
        before_empty = ledger.path.read_bytes()
        for bad_payload in (
            {"confirmed": 1, "binding": empty_binding},
            {"confirmed": True, "binding": binding},
            {"confirmed": True, "binding": empty_binding, "path": "raw"},
        ):
            bad = api.confirm_backup_workbench_empty_target_root(bad_payload)
            assert bad["ok"] is False
        assert ledger.path.read_bytes() == before_empty
        confirmed = api.confirm_backup_workbench_empty_target_root(
            {"confirmed": True, "binding": empty_binding}
        )
        assert confirmed["ok"] is True
        assert confirmed["empty_root_confirmed"] is True
        assert "alias" not in confirmed
        assert _scope_facts(ctx)["target_consent"].get(
            "empty_root_confirmed"
        ) is True
        replay_empty = api.confirm_backup_workbench_empty_target_root(
            {"confirmed": True, "binding": empty_binding}
        )
        assert replay_empty["ok"] is False
        assert replay_empty["error"]["code"] == (
            "WORKBENCH_CONFIRMATION_INVALID"
        )
        ready = wait_check(ctx["host"])
        assert ready["classification"] == "safe_same_source", ready
        guide = api.get_backup_workbench_status()
        assert guide["empty_root_confirmed"] is True
        assert guide["main_status"] != "covered"
        assert guide["main_status"] == "first_backup_required"
        assert "手动备份" in (guide["main_text"] + guide["main_detail"])
        assert guide["actions"]["empty_target_root"] == {
            "available": False,
            "binding": None,
        }
        assert guide["actions"]["target_consent"] == {
            "available": False,
            "binding": None,
        }
        rendered = json.dumps(
            [status, status2, status3, confirmed, replay_empty, guide],
            ensure_ascii=False,
        )
        for sentinel in _sentinel_values(ctx):
            assert sentinel not in rendered
        assert "alias" not in status3


def test_binding_invalid_after_target_switch_and_access_guards(tmp_path):
    (tmp_path / "race").mkdir()
    (tmp_path / "guards").mkdir()
    with real_host(tmp_path / "race") as ctx:
        api, ticket = _make_api(ctx)
        status = api.get_backup_workbench_status()
        binding = status["actions"]["target_consent"]["binding"]
        before = ctx["ledger"].path.read_bytes()
        endpoint = ctx["store"].load()
        ctx["store"].save(
            url=f"https://127.0.0.1:{ctx['port']}/other/",
            username=endpoint.username,
            password=endpoint.password,
        )
        stale = api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": binding}
        )
        assert stale["ok"] is False
        assert stale["error"]["code"] == "WORKBENCH_CONFIRMATION_INVALID"
        assert ctx["ledger"].path.read_bytes() == before

    with real_host(tmp_path / "guards") as ctx:
        # Not ready: status is a safe unavailable view and actions refuse.
        api_not_ready, _ = _make_api(ctx, bind=False)
        before = ctx["ledger"].path.read_bytes()
        not_ready_view = api_not_ready.get_backup_workbench_status()
        assert not_ready_view["available"] is False
        assert not_ready_view["main_status"] == "unavailable"
        assert not_ready_view["error"]["code"] == "BRIDGE_NOT_READY"
        assert not_ready_view["actions"]["manual_check"]["available"] is False
        for call in (
            lambda: api_not_ready.start_backup_workbench_check(),
            lambda: api_not_ready.set_backup_workbench_unsaved_input(
                {"seq": 1, "unsaved_input": True}
            ),
            lambda: api_not_ready.confirm_backup_workbench_target_consent(
                {"confirmed": True, "binding": "x"}
            ),
            lambda: api_not_ready.confirm_backup_workbench_empty_target_root(
                {"confirmed": True, "binding": "x"}
            ),
        ):
            result = call()
            assert result["ok"] is False
            assert result["error"]["code"] == "BRIDGE_NOT_READY"
        assert ctx["ledger"].path.read_bytes() == before

        api, ticket = _make_api(ctx)
        good = api.get_backup_workbench_status()
        assert good["actions"]["target_consent"]["available"] is True
        binding = good["actions"]["target_consent"]["binding"]

        api._block_native_io()
        blocked_view = api.get_backup_workbench_status()
        assert blocked_view["available"] is False
        assert blocked_view["error"]["code"] == "HOST_SWITCHING"
        assert api.start_backup_workbench_check()["error"]["code"] == (
            "HOST_SWITCHING"
        )
        assert api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": binding}
        )["error"]["code"] == "HOST_SWITCHING"
        api._native_io_blocked = False

        api._close_coordinator = SimpleNamespace(_state="closing")
        closing_view = api.get_backup_workbench_status()
        assert closing_view["available"] is False
        assert closing_view["error"]["code"] == "HOST_CLOSING"
        assert api.start_backup_workbench_check()["error"]["code"] == (
            "HOST_CLOSING"
        )
        api._close_coordinator = None

        ctx["host"]._recovery_required = True
        maintenance_view = api.get_backup_workbench_status()
        assert maintenance_view["main_status"] == "maintenance_blocked"
        assert maintenance_view["actions"]["manual_check"]["available"] is False
        assert maintenance_view["actions"]["target_consent"]["available"] is False
        assert api.start_backup_workbench_check()["error"]["code"] == (
            "MAINTENANCE_ACTIVE"
        )
        ctx["host"]._recovery_required = False

        ctx["host"].startup_state = lambda: {"state": "recovery_required"}
        assert api.start_backup_workbench_check()["error"]["code"] == (
            "MAINTENANCE_ACTIVE"
        )
        assert api.set_backup_workbench_unsaved_input(
            {"seq": 1, "unsaved_input": True, "page_ticket": ticket}
        )["error"]["code"] == "MAINTENANCE_ACTIVE"
        del ctx["host"].startup_state

        api._retire()
        retired_view = api.get_backup_workbench_status()
        assert retired_view["available"] is False
        assert retired_view["error"]["code"] == "HOST_RETIRED"
        assert api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": binding}
        )["error"]["code"] == "HOST_RETIRED"

        # Permission/host missing: no raw exception leaks.
        api_no_host, _ = _make_api(ctx, bind=False)
        api_no_host._maintenance_host = None
        api_no_host.get_bootstrap()
        api_no_host.page_ready(
            {
                "bridge_protocol": d1_host_api.BRIDGE_PROTOCOL,
                "page_ticket": api_no_host._page_ticket,
            }
        )
        missing_view = api_no_host.get_backup_workbench_status()
        assert missing_view["available"] is False
        assert missing_view["error"]["code"] == "HOST_CORE_UNAVAILABLE"
        assert api_no_host.start_backup_workbench_check()["error"]["code"] == (
            "HOST_CORE_UNAVAILABLE"
        )


def test_internal_errors_are_not_exposed_to_page(tmp_path, monkeypatch):
    with real_host(tmp_path) as ctx:
        api, ticket = _make_api(ctx)
        sentinel = "SENTINEL_INTERNAL_PATH_URL_ACCOUNT"
        status = api.get_backup_workbench_status()
        binding = status["actions"]["target_consent"]["binding"]

        def broken_status():
            raise RuntimeError(sentinel)

        monkeypatch.setattr(
            ctx["host"], "backup_workbench_status_with_context", broken_status
        )
        failed_view = api.get_backup_workbench_status()
        assert failed_view["available"] is False
        assert failed_view["main_status"] == "unavailable"
        assert "error" in failed_view
        assert sentinel not in json.dumps(failed_view, ensure_ascii=False)
        monkeypatch.undo()
        fresh = api.get_backup_workbench_status()
        binding = fresh["actions"]["target_consent"]["binding"]

        def broken_grant(**_kwargs):
            raise RuntimeError(sentinel)

        monkeypatch.setattr(
            ctx["host"], "grant_webdav_continuity_consent", broken_grant
        )
        failed_action = api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": binding}
        )
        assert failed_action["ok"] is False
        assert failed_action["error"]["code"] == "WORKBENCH_ACTION_FAILED"
        assert sentinel not in json.dumps(failed_action, ensure_ascii=False)
        monkeypatch.undo()
        # The failed action consumed its one-time binding.
        retry = api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": binding}
        )
        assert retry["ok"] is False
        assert retry["error"]["code"] == "WORKBENCH_CONFIRMATION_INVALID"


def test_b2_late_status_after_page_rebind_is_discarded_without_clearing_new_binding(
    tmp_path, monkeypatch
):
    with real_host(tmp_path) as ctx:
        api, ticket = _make_api(ctx)
        real_fetch = api._workbench_fetch_status
        entered = threading.Event()
        release = threading.Event()
        first = {"seen": False}

        def gated_fetch(host):
            result = real_fetch(host)
            if not first["seen"]:
                first["seen"] = True
                entered.set()
                assert release.wait(10.0)
            return result

        monkeypatch.setattr(api, "_workbench_fetch_status", gated_fetch)
        old_result = {}

        def run_old_status():
            old_result["view"] = api.get_backup_workbench_status()

        thread = threading.Thread(target=run_old_status)
        thread.start()
        assert entered.wait(10.0)
        # The page is rebound before the old _workbench_fetch_status returns.
        _rebind(api)
        fresh = api.get_backup_workbench_status()
        assert fresh["available"] is True
        binding = fresh["actions"]["target_consent"]["binding"]
        assert isinstance(binding, str)
        release.set()
        thread.join(timeout=10)
        assert not thread.is_alive()
        late = old_result["view"]
        assert late["available"] is False
        assert late["error"]["code"] in {
            "INVALID_PAGE_BINDING",
            "BRIDGE_NOT_READY",
        }
        assert late["actions"]["target_consent"] == {
            "available": False,
            "binding": None,
        }
        assert late["actions"]["manual_check"] == {"available": False}
        confirmed = api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": binding}
        )
        assert confirmed["ok"] is True, confirmed


def test_b2_inflight_old_confirmation_does_not_disturb_new_page_binding(
    tmp_path, monkeypatch
):
    with real_host(tmp_path) as ctx:
        api, ticket = _make_api(ctx)
        initial = api.get_backup_workbench_status()
        old_binding = initial["actions"]["target_consent"]["binding"]
        real_fetch = api._workbench_fetch_status
        entered = threading.Event()
        release = threading.Event()
        first = {"seen": False}

        def gated_fetch(host):
            result = real_fetch(host)
            if not first["seen"]:
                first["seen"] = True
                entered.set()
                assert release.wait(10.0)
            return result

        monkeypatch.setattr(api, "_workbench_fetch_status", gated_fetch)
        old_action = {}

        def run_old_confirm():
            old_action["result"] = api.confirm_backup_workbench_target_consent(
                {"confirmed": True, "binding": old_binding}
            )

        thread = threading.Thread(target=run_old_confirm)
        thread.start()
        assert entered.wait(10.0)
        _rebind(api)
        fresh = api.get_backup_workbench_status()
        new_binding = fresh["actions"]["target_consent"]["binding"]
        assert isinstance(new_binding, str)
        release.set()
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert old_action["result"]["ok"] is False
        assert old_action["result"]["error"]["code"] == (
            "WORKBENCH_CONFIRMATION_INVALID"
        )
        confirmed = api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": new_binding}
        )
        assert confirmed["ok"] is True, confirmed


def test_b3_empty_root_binding_rechecks_local_n_at_host_entry(
    tmp_path, monkeypatch
):
    with real_host(tmp_path) as ctx:
        api, ticket = _make_api(ctx)
        status = api.get_backup_workbench_status()
        consent_binding = status["actions"]["target_consent"]["binding"]
        granted = api.confirm_backup_workbench_target_consent(
            {"confirmed": True, "binding": consent_binding}
        )
        assert granted["ok"] is True
        wait_check(ctx["host"])
        ready_status = api.get_backup_workbench_status()
        empty_action = ready_status["actions"]["empty_target_root"]
        assert empty_action["available"] is True
        empty_binding = empty_action["binding"]
        real_confirm = ctx["host"].confirm_webdav_empty_target_root
        edited = {"done": False}

        def edit_then_confirm(**kwargs):
            if not edited["done"]:
                edited["done"] = True
                edit_local(ctx, "B3 确认前实际编辑推进N")
            return real_confirm(**kwargs)

        monkeypatch.setattr(
            ctx["host"], "confirm_webdav_empty_target_root", edit_then_confirm
        )
        result = api.confirm_backup_workbench_empty_target_root(
            {"confirmed": True, "binding": empty_binding}
        )
        assert edited["done"] is True
        assert result["ok"] is False
        assert result["error"]["code"] == "WEBDAV_SCOPE_CHANGED"
        assert not _scope_facts(ctx)["target_consent"].get(
            "empty_root_confirmed"
        )


def test_status_exposes_local_save_key_independent_of_target(tmp_path):
    with real_host(tmp_path) as ctx:
        api, _ticket = _make_api(ctx)
        initial = api.get_backup_workbench_status()
        assert "last_local_save_at" in initial
        assert initial["last_local_save_at"] is None
        edit_local(ctx, "E local save")
        after = api.get_backup_workbench_status()
        assert isinstance(after["last_local_save_at"], str)
        assert after["last_local_save_at"].endswith("Z")
