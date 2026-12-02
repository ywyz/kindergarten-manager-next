"""Pre-profile onboarding state is durable and never browser-origin bound."""

from __future__ import annotations

import json

import d1_host_api


def test_ui_state_round_trips_before_a_profile_exists(tmp_path):
    path = tmp_path / "ui-state.json"
    host = d1_host_api.D1HostApi(launch_token="synthetic", ui_state_path=path)

    assert host.get_ui_state() == {
        "setup_guide_seen": False,
        "setup_services_seen": False,
    }
    result = host.set_ui_state({"setup_guide_seen": True})
    assert result["ok"] is True
    assert result["setup_guide_seen"] is True
    assert result["setup_services_seen"] is False
    result = host.set_ui_state({"setup_services_seen": True})
    assert result["ok"] is True
    assert result["setup_guide_seen"] is True
    assert result["setup_services_seen"] is True
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "setup_guide_seen": True,
        "setup_services_seen": True,
    }

    reopened = d1_host_api.D1HostApi(launch_token="other", ui_state_path=path)
    assert reopened.get_ui_state() == {
        "setup_guide_seen": True,
        "setup_services_seen": True,
    }


def test_ui_state_corruption_is_off_and_write_stays_atomic(tmp_path):
    path = tmp_path / "ui-state.json"
    path.write_text("{not-json", encoding="utf-8")
    host = d1_host_api.D1HostApi(launch_token="synthetic", ui_state_path=path)

    assert host.get_ui_state() == {
        "setup_guide_seen": False,
        "setup_services_seen": False,
    }
    assert host.set_ui_state({"setup_guide_seen": True})["ok"] is True
    assert host.get_ui_state()["setup_guide_seen"] is True
    assert not list(tmp_path.glob("*.tmp"))


def test_retired_host_never_writes_old_archive_ui_state(tmp_path):
    path = tmp_path / "ui-state.json"
    path.write_text(
        json.dumps({"setup_guide_seen": True, "setup_services_seen": True}),
        encoding="utf-8",
    )
    host = d1_host_api.D1HostApi(launch_token="synthetic", ui_state_path=path)
    host._retire()

    result = host.set_ui_state({"setup_guide_seen": False})
    assert result["ok"] is False
    assert result["error"]["code"] == "HOST_RETIRED"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "setup_guide_seen": True,
        "setup_services_seen": True,
    }
