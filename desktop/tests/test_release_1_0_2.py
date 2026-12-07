"""Current 1.0.2 stable identity, upgrade ordering and prompt compatibility."""

from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path

import d1_main
import update_github
import update_identity
from update_identity import AppIdentity, version_key
from update_manifest import ManifestError


def _stable_release(
    tag: str = "v1.0.2", published_at: str = "2026-12-04T00:00:00Z"
) -> bytes:
    names = (update_github.MANIFEST_ASSET, update_github.PACKAGE_ASSET)
    return json.dumps(
        {
            "tag_name": tag,
            "draft": False,
            "prerelease": False,
            "published_at": published_at,
            "body": "合成 1.0.2 正式版更新",
            "assets": [
                {
                    "name": name,
                    "browser_download_url": (
                        f"https://github.com/{update_github.GITHUB_REPO}/releases/"
                        f"download/{tag}/{name}"
                    ),
                }
                for name in names
            ],
        }
    ).encode("utf-8")


def test_default_source_identity_is_stable_1_0_2():
    identity = update_identity.load_app_identity()
    assert update_identity.APP_VERSION == "1.0.2"
    assert identity.version == "1.0.2"
    assert identity.channel == "stable"
    assert version_key("1.0.2") > version_key("1.0.1")
    assert version_key("1.0.2") > version_key("1.0.2-test.20261207v99")
    assert version_key("1.0.2") > version_key("1.0.2-listening-test.99")


def test_stable_1_0_1_upgrades_to_1_0_2_on_the_same_channel():
    release = update_github.parse_latest_release(_stable_release(), "1.0.1")
    assert release.version == "1.0.2"
    assert release.channel == "stable"
    assert release.assets_complete is True


def test_stable_1_0_2_is_offered_to_the_matching_preview():
    release = update_github.parse_latest_release(_stable_release(), "1.0.2-test.3")
    assert release.version == "1.0.2"
    assert release.channel == "stable"


def test_repeated_and_older_stable_releases_are_not_offered_to_1_0_2():
    for tag in ("v1.0.2", "v1.0.1", "v1.0.0"):
        try:
            update_github.parse_latest_release(_stable_release(tag), "1.0.2")
        except ManifestError as exc:
            assert exc.code == "UPDATE_NO_NEW_VERSION"
        else:  # pragma: no cover - the assertion above is the contract
            raise AssertionError(f"{tag} must not be offered over 1.0.2")


def test_stable_1_0_2_is_not_offered_to_a_newer_preview():
    try:
        update_github.parse_latest_release(
            _stable_release(), "1.0.3-listening-test.1"
        )
    except ManifestError as exc:
        assert exc.code == "UPDATE_STABLE_BELOW_INSTALLED"
    else:  # pragma: no cover - the assertion above is the contract
        raise AssertionError("v1.0.2 must not be offered to preview 1.0.3")


def test_stable_1_0_2_must_be_published_after_a_date_bearing_preview():
    installed = "1.0.2-test.20261207v1"
    try:
        update_github.parse_latest_release(
            _stable_release(published_at="2026-12-07T15:59:59Z"), installed
        )
    except ManifestError as exc:
        assert exc.code == "UPDATE_STABLE_BELOW_INSTALLED"
    else:  # pragma: no cover - the assertion above is the contract
        raise AssertionError("same Shanghai day stable must not replace the preview")

    release = update_github.parse_latest_release(
        _stable_release(published_at="2026-12-08T00:00:00Z"), installed
    )
    assert release.version == "1.0.2"
    assert release.channel == "stable"


def _identity(version: str, channel: str = "stable") -> AppIdentity:
    return AppIdentity(
        app_id=update_identity.APP_ID,
        app_name=update_identity.APP_NAME,
        channel=channel,
        version=version,
        build_id="f7ac37b2-8af4-4aa6-847b-345a73a9e25c",
        package_format=update_identity.PACKAGE_FORMAT,
        platform=update_identity.PLATFORM,
        arch=update_identity.ARCH,
        python=update_identity.PYTHON_VERSION,
        database_revision="20261201_0030_local_weekly_domain",
    )


def test_source_launch_reports_its_real_1_0_2_identity(monkeypatch):
    runtime = types.SimpleNamespace(current_revision="")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(
        update_identity,
        "load_app_identity",
        lambda **_kwargs: _identity("1.0.2"),
    )
    prompt, profile = d1_main._initialize_runtime_identity(runtime)
    assert runtime.app_version == "1.0.2"
    assert prompt == "0.1.0"
    assert profile == "full"


def test_1_0_2_launch_keeps_the_separate_0_1_prompt_contract(monkeypatch):
    from app.local import prompt_package

    runtime = types.SimpleNamespace(
        current_revision="20261201_0030_local_weekly_domain"
    )
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        update_identity, "load_app_identity", lambda **_kwargs: _identity("1.0.2")
    )
    prompt, profile = d1_main._initialize_runtime_identity(runtime)
    assert runtime.app_version == "1.0.2"
    assert prompt == "0.1.0"
    assert prompt == prompt_package.PACKAGED_CLIENT_VERSION
    assert profile == "full"
    assert runtime.release_profile == "full"


def test_project_version_metadata_agrees_with_stable_1_0_2():
    repo = Path(__file__).resolve().parents[2]
    version = update_identity.APP_VERSION
    assert version == "1.0.2"
    pyproject = (repo / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE)
    assert match is not None and match.group(1) == version
    uv_lock = (repo / "backend" / "uv.lock").read_text(encoding="utf-8")
    match = re.search(
        r'\[\[package\]\]\nname = "kindergarten-manager-backend"\n'
        r'version = "([^"]+)"',
        uv_lock,
    )
    assert match is not None and match.group(1) == version
    package = json.loads(
        (repo / "frontend" / "package.json").read_text(encoding="utf-8")
    )
    assert package["version"] == version
    lock = json.loads(
        (repo / "frontend" / "package-lock.json").read_text(encoding="utf-8")
    )
    assert lock["version"] == version
    assert lock["packages"][""]["version"] == version
    collaboration = (
        repo / "backend" / "app" / "collaboration" / "app.py"
    ).read_text(encoding="utf-8")
    assert f'version="{version}"' in collaboration
    build = (repo / "desktop" / "build_e14.py").read_text(encoding="utf-8")
    assert f'package_info.get("version", "{version}")' in build
