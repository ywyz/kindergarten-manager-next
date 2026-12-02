"""Restricted frozen profile: bootstrap and native export boundaries."""

from __future__ import annotations

import sys
from pathlib import Path

import d1_host_api
import d1_main
from app.local import release_profile as profiles
from update_identity import AppIdentity


def test_restricted_plans_host_bootstrap_and_native_exports():
    stable = d1_host_api.D1HostApi(
        launch_token="synthetic",
        release_profile=profiles.STABLE_PLANS,
    )
    bootstrap = stable.get_bootstrap()
    assert bootstrap["release_profile"] == profiles.STABLE_PLANS
    assert set(bootstrap["allowed_modules"]) == {
        "workbench", "todos", "daily", "weekly", "collaboration", "settings"
    }
    for method in (
        stable.save_observation_export,
        stable.get_observation_export_result,
        stable.reconcile_observation_export_result,
        stable.save_listening_export,
        stable.get_listening_export_result,
    ):
        assert method({"export_id": "x", "filename": "x.docx"}) == {
            "status": "failed",
            "code": "MODULE_UNAVAILABLE",
            "message": "该模块未在当前版本开放",
        }

    full = d1_host_api.D1HostApi(
        launch_token="synthetic",
        release_profile=profiles.FULL,
    )
    full_bootstrap = full.get_bootstrap()
    assert full_bootstrap["release_profile"] == profiles.FULL
    assert set(full_bootstrap["allowed_modules"]) == set(profiles.MODULES)
    # The full/profile host keeps the existing bridge entry (it only answers
    # BRIDGE_NOT_READY before a page handshake, not MODULE_UNAVAILABLE).
    assert full.get_observation_export_result({})["code"] != "MODULE_UNAVAILABLE"


def test_trusted_stable_identity_keeps_full_host_and_native_exports():
    profile = profiles.resolve_release_profile(
        frozen=True, identity_valid=True, channel="stable"
    )
    assert profile == profiles.FULL
    host = d1_host_api.D1HostApi(
        launch_token="synthetic",
        release_profile=profile,
    )
    bootstrap = host.get_bootstrap()
    assert bootstrap["release_profile"] == profiles.FULL
    assert set(bootstrap["allowed_modules"]) == set(profiles.MODULES)
    assert (
        host.get_observation_export_result({})["code"]
        != "MODULE_UNAVAILABLE"
    )
    assert (
        host.get_listening_export_result({})["code"]
        != "MODULE_UNAVAILABLE"
    )


def test_release_profile_comes_from_validated_frozen_identity(monkeypatch):
    class Runtime:
        current_revision = "20261201_0030_local_weekly_domain"

    stable_identity = AppIdentity(
        app_id="kindergarten-manager-next",
        app_name="KindergartenManager",
        channel="stable",
        version="1.0.0",
        build_id="f7ac37b2-8af4-4aa6-847b-345a73a9e25c",
        package_format="pyinstaller-onedir-zip-v1",
        platform="windows",
        arch="x64",
        python="3.14.10",
        database_revision=Runtime.current_revision,
    )
    import update_identity

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(
        update_identity, "load_app_identity", lambda **_kwargs: stable_identity
    )
    assert d1_main._release_profile(Runtime()) == profiles.FULL

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert d1_main._release_profile(Runtime()) == profiles.FULL
    monkeypatch.setattr(
        update_identity,
        "load_app_identity",
        lambda **_kwargs: AppIdentity(
            **{**stable_identity.as_dict(), "channel": "preview",
               "version": "0.1.0-listening-test.1"}
        ),
    )
    assert d1_main._release_profile(Runtime()) == profiles.FULL
    monkeypatch.setattr(
        update_identity,
        "load_app_identity",
        lambda **_kwargs: AppIdentity(
            **{**stable_identity.as_dict(), "channel": "unknown"}
        ),
    )
    assert d1_main._release_profile(Runtime()) == profiles.STABLE_PLANS
    monkeypatch.setattr(update_identity, "load_app_identity", lambda **_kwargs: None)
    assert d1_main._release_profile(Runtime()) == profiles.STABLE_PLANS


def test_stable_installer_app_id_matches_update_registry_key():
    import update_paths

    repo = Path(__file__).resolve().parents[2]
    iss = (
        repo / ".github" / "scripts" / "windows11-signed-preview-installer.iss"
    ).read_text(encoding="utf-8-sig")
    assert "D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70" in iss
    assert (
        "D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70"
        in update_paths.STABLE_UNINSTALL_KEY
    )
    assert (
        "FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823"
        in update_paths.PREVIEW_UNINSTALL_KEY
    )
