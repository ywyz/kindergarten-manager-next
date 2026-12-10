"""Preview numbering: date-bearing ``X.Y.Z-test.YYYYMMDD[vK]`` and legacy forms.

Legacy ``X.Y.Z-test.N`` and ``X.Y.Z-listening-test.N`` keep their numeric
sequence.  A stable ``X.Y.Z`` keeps its existing identity and sorts above every
preview of the same base, while a stale stable release never replaces a
date-bearing preview.  Nothing here builds, signs, installs, publishes or
touches the network.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)

import build_update_helper
import build_version_info
import update_github
import update_helper
import update_identity
import update_install
import update_trust
import verify_e14_package
from update_identity import is_preview_version, version_key
from update_manifest import (
    ManifestError,
    canonical_json,
    parse_signed_manifest,
)

KEY = Ed25519PrivateKey.generate()
PUBLIC = KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
CURRENT_DB = "20261201_0030_local_weekly_domain"
BUILD_ID = "f7ac37b2-8af4-4aa6-847b-345a73a9e25c"

NEW_PREVIEW = "1.0.1-test.20261208"
OLD_PREVIEW = "1.0.1-listening-test.20261208"
DATE_INDEXED_PREVIEW = "1.0.2-test.20261207v1"
STABLE = "1.0.1"


@pytest.mark.parametrize(
    "value",
    (
        NEW_PREVIEW,
        OLD_PREVIEW,
        DATE_INDEXED_PREVIEW,
        "1.0.2-test.20261207",
        "12.34.56-test.20261207v10",
        "0.1.0-test.0",
        "0.1.0-listening-test.0",
        "12.34.56-test.789",
        "12.34.56-listening-test.789",
    ),
)
def test_is_preview_version_accepts_all_supported_spellings(value):
    assert is_preview_version(value) is True


@pytest.mark.parametrize(
    "value",
    (
        STABLE,
        "0.1.0",
        "1.0.1-test",
        "1.0.1-test.",
        "1.0.1-test.01",
        "1.0.1-listening-test.01",
        "1.0.1-test.1.2",
        "1.0.1-test.-1",
        "1.0.1-test.+1",
        "1.0.1-test.1\n",
        "1.0.1-test.1 ",
        "1.0.1-test.\u0661",
        "1.0.1-Test.1",
        "1.0.1-LISTENING-TEST.1",
        "1.0.1-beta.1",
        "1.0.1-preview.1",
        "1.0.1-listening-preview.1",
        "v1.0.1-test.1",
        "1.0.2-test.20261207v0",
        "1.0.2-test.20261207v01",
        "1.0.2-test.20261207V1",
        "1.0.2-test.20260230v1",
        "1.0.2-test.20261207v\u0661",
        "1.0.2-listening-test.20261207v1",
        "1.0.2-test.20261207v1.2",
        "1.0.1-test.1-extra",
        "01.0.1-test.1",
        "1.0.1-listening-test",
        "",
        None,
        1,
        b"1.0.1-test.1",
    ),
)
def test_is_preview_version_rejects_stable_malformed_and_non_ascii(value):
    assert is_preview_version(value) is False


def test_stable_keeps_its_key_and_sorts_above_same_base_previews():
    assert version_key(STABLE) == ((1, 0, 1), 1, 0)
    assert version_key(NEW_PREVIEW) == ((1, 0, 1), 0, (1, 20261208, 0))
    assert version_key(DATE_INDEXED_PREVIEW) == ((1, 0, 2), 0, (1, 20261207, 1))
    assert version_key(STABLE) > version_key(NEW_PREVIEW)
    assert version_key(STABLE) > version_key(OLD_PREVIEW)
    assert version_key("1.0.2") > version_key("1.0.2-test.20261207v99")
    assert version_key("1.0.2") > version_key(STABLE)
    assert version_key("1.0.2-test.1") > version_key(STABLE)
    assert version_key("1.0.1-test.9") < version_key("1.0.1-test.10")


def test_date_previews_order_by_calendar_day_then_numeric_index():
    assert version_key("1.0.2-test.20261207") < version_key(
        "1.0.2-test.20261207v1"
    )
    assert version_key("1.0.2-test.20261207v1") < version_key(
        "1.0.2-test.20261207v2"
    )
    assert version_key("1.0.2-test.20261207v2") < version_key(
        "1.0.2-test.20261207v10"
    )
    assert version_key("1.0.2-test.20261207v99") < version_key(
        "1.0.2-test.20261208"
    )
    assert version_key("1.0.2-test.20261208") < version_key(
        "1.0.2-test.20261208v1"
    )
    assert version_key("1.0.2-test.20261208v99") < version_key(
        "1.0.2-test.20261209"
    )
    assert version_key("1.0.2-test.20261209") > version_key(
        "1.0.2-test.20261208v99"
    )
    assert version_key("1.0.2-test.20261207v1") > version_key("1.0.2-test.3")


def test_both_spellings_share_one_numeric_sequence():
    assert version_key(NEW_PREVIEW) == version_key(OLD_PREVIEW)
    assert version_key("1.0.2-test.20261208") == version_key(
        "1.0.2-listening-test.20261208"
    )
    assert version_key("1.0.1-test.9") == version_key("1.0.1-listening-test.9")
    assert version_key("1.0.1-test.9") < version_key("1.0.1-listening-test.10")
    assert version_key("1.0.1-listening-test.9") < version_key("1.0.1-test.10")


@pytest.mark.parametrize(
    "value",
    (
        "1.0.1-test.01",
        "1.0.1-preview.1",
        "1.0.1-test.1\n",
        "1.0.2-test.20261207v0",
        "1.0.2-listening-test.20261207v1",
        "1.0.1",
        "",
    ),
)
def test_version_key_rejects_malformed_values_outside_the_real_shapes(value):
    if value == "1.0.1":
        assert version_key(value) == ((1, 0, 1), 1, 0)
        return
    with pytest.raises(ValueError):
        version_key(value)


def test_release_identity_resolvers_accept_all_preview_spellings():
    for version in (NEW_PREVIEW, OLD_PREVIEW, DATE_INDEXED_PREVIEW):
        assert build_update_helper.resolve_release_identity(version, None) == (
            version,
            "preview",
        )
        assert verify_e14_package.resolve_release_identity(
            version, "preview"
        ) == (version, "preview")
    assert build_update_helper.resolve_release_identity(STABLE, None) == (
        STABLE,
        "stable",
    )
    assert verify_e14_package.resolve_release_identity() == (
        verify_e14_package.DEFAULT_APP_VERSION,
        verify_e14_package.DEFAULT_CHANNEL,
    )
    # STABLE is the historical 1.0.1 fixture identity used by the ordering
    # checks above; the current build default has advanced to 1.0.2.
    assert verify_e14_package.DEFAULT_APP_VERSION == "1.0.2"
    assert verify_e14_package.DEFAULT_CHANNEL == "stable"


@pytest.mark.parametrize(
    ("version", "channel"),
    (
        (NEW_PREVIEW, "stable"),
        (OLD_PREVIEW, "stable"),
        (DATE_INDEXED_PREVIEW, "stable"),
        (STABLE, "preview"),
        ("1.0.1-test.01", "preview"),
        ("1.0.2-test.20261207v0", "preview"),
        ("1.0.2-listening-test.20261207v1", "preview"),
        ("1.0.1-beta.1", "preview"),
    ),
)
def test_release_identity_resolvers_reject_channel_and_marker_mismatch(
    version, channel
):
    with pytest.raises(SystemExit):
        build_update_helper.resolve_release_identity(version, channel)
    with pytest.raises(ValueError):
        verify_e14_package.resolve_release_identity(version, channel)


def _packaged_identity(version, channel):
    return {
        "app_id": update_identity.APP_ID,
        "app_name": update_identity.APP_NAME,
        "channel": channel,
        "version": version,
        "build_id": BUILD_ID,
        "package_format": update_identity.PACKAGE_FORMAT,
        "platform": update_identity.PLATFORM,
        "arch": update_identity.ARCH,
        "python": update_identity.PYTHON_VERSION,
        "database_revision": CURRENT_DB,
    }


def test_packaged_identity_accepts_both_spellings_with_preview_channel():
    for version in (NEW_PREVIEW, OLD_PREVIEW):
        assert update_identity._valid_packaged_identity(
            _packaged_identity(version, "preview"), CURRENT_DB
        )
    assert update_identity._valid_packaged_identity(
        _packaged_identity(STABLE, "stable"), CURRENT_DB
    )


@pytest.mark.parametrize(
    ("version", "channel"),
    (
        (NEW_PREVIEW, "stable"),
        (OLD_PREVIEW, "stable"),
        (STABLE, "preview"),
        ("1.0.1-test.01", "preview"),
        ("1.0.1-beta.1", "preview"),
    ),
)
def test_packaged_identity_rejects_channel_and_marker_mismatch(version, channel):
    assert not update_identity._valid_packaged_identity(
        _packaged_identity(version, channel), CURRENT_DB
    )


def _plan(root, identity):
    app = root / "app"
    app.mkdir(parents=True, exist_ok=True)
    (app / "_internal").mkdir(parents=True, exist_ok=True)
    (app / "_internal" / "build_identity.json").write_text(
        json.dumps(identity), encoding="utf-8"
    )
    return update_install.InstallPlan(
        schema_version=update_install.PLAN_SCHEMA,
        plan_id="p1",
        nonce="n1",
        created_at="2026-12-08T00:00:00Z",
        current=dict(identity),
        target={},
        old_process={},
        data_dir=str(root / "data"),
        credential_root=str(root / "credentials"),
        install_root=str(root),
        install_app_dir=str(app),
        backup_dir=str(root / "backup"),
        state_dir=str(root / "state"),
        staging_dir=str(root / "staging"),
        package_zip=str(root / "package.zip"),
        metadata_path=str(root / "metadata.json"),
        release_config="",
        helper_path=str(root / "updater" / "KindergartenManagerUpdater.exe"),
        new_app_path=str(app / "KindergartenManager.exe"),
    )


def test_installed_identity_reads_both_preview_spellings(tmp_path):
    for index, version in enumerate((NEW_PREVIEW, OLD_PREVIEW)):
        identity = _packaged_identity(version, "preview")
        actual = update_helper._read_installed_identity(
            _plan(tmp_path / f"accepted-{index}", identity)
        )
        assert actual["version"] == version
        assert actual["channel"] == "preview"


@pytest.mark.parametrize(
    ("version", "channel"),
    (
        (NEW_PREVIEW, "stable"),
        (OLD_PREVIEW, "stable"),
        (STABLE, "preview"),
        ("1.0.1-test.01", "preview"),
    ),
)
def test_installed_identity_rejects_channel_and_marker_mismatch(
    tmp_path, version, channel
):
    with pytest.raises(update_install.InstallPlanError) as caught:
        update_helper._read_installed_identity(
            _plan(tmp_path, _packaged_identity(version, channel))
        )
    assert caught.value.code == "INSTALL_OLD_IDENTITY_INVALID"


@pytest.mark.parametrize(
    ("version", "expected"),
    (
        (NEW_PREVIEW, (1, 0, 1, 0)),
        (OLD_PREVIEW, (1, 0, 1, 0)),
        (DATE_INDEXED_PREVIEW, (1, 0, 2, 0)),
        ("1.0.2-test.20261207", (1, 0, 2, 0)),
        (STABLE, (1, 0, 1, 0)),
    ),
)
def test_pe_numeric_version_accepts_all_preview_spellings(version, expected):
    assert build_version_info.numeric_version(version) == expected


@pytest.mark.parametrize(
    "version",
    (
        "1.0.1-test",
        "1.0.1-test.01",
        "1.0.1-listening-test.01",
        "1.0.1-preview.1",
        "1.0.1-beta.1",
        "1.0.1-test.1\n",
        "v1.0.1-test.1",
        "1.0.2-test.20261207v0",
        "1.0.2-test.20261207v01",
        "1.0.2-listening-test.20261207v1",
        "1.0.1.2",
    ),
)
def test_pe_numeric_version_rejects_malformed_markers(version):
    with pytest.raises(build_version_info.VersionInfoError):
        build_version_info.numeric_version(version)


def _release_item(tag, *, draft=False, prerelease=True, assets=True):
    names = (
        [update_github.MANIFEST_ASSET, update_github.PACKAGE_ASSET]
        if assets
        else [update_github.PACKAGE_ASSET]
    )
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "published_at": "2026-12-08T00:00:00Z",
        "body": "synthetic preview",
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


def _preview_page(items):
    return json.dumps(items).encode("utf-8")


def test_preview_discovery_mixes_both_spellings_with_numeric_order():
    raw = _preview_page(
        [
            _release_item("v1.0.1-test.3"),
            _release_item("v1.0.1-listening-test.10"),
            _release_item("v1.0.1-test.9"),
        ]
    )
    releases, item_count, preview_count = update_github.parse_preview_release_page(
        raw
    )
    assert item_count == 3
    assert preview_count == 3
    assert {release.version for release in releases} == {
        "1.0.1-test.3",
        "1.0.1-listening-test.10",
        "1.0.1-test.9",
    }
    selected = update_github.select_preview_release(releases, "1.0.1-test.2")
    assert selected is not None
    assert version_key(selected.version) == version_key(
        "1.0.1-listening-test.10"
    )


def test_preview_discovery_skips_drafts_stable_and_malformed_markers():
    raw = _preview_page(
        [
            _release_item("v1.0.1", prerelease=False),
            _release_item("v1.0.1-test.11", draft=True),
            _release_item("v1.0.2", prerelease=True),
            _release_item("v1.0.1-preview.1"),
            _release_item("v1.0.1-test.01"),
            _release_item("v1.0.1-listening-test.1\n"),
            _release_item("v1.0.2-test.20261207v0"),
            _release_item("v1.0.2-test.20261207v01"),
            _release_item("v1.0.2-listening-test.20261207v1"),
            _release_item("v1.0.1-test.12", assets=False),
        ]
    )
    releases, item_count, preview_count = update_github.parse_preview_release_page(
        raw
    )
    assert item_count == 10
    assert preview_count == 1
    assert releases[0].version == "1.0.1-test.12"
    assert releases[0].channel == "preview"
    assert releases[0].assets_complete is False
    assert releases[0].missing_assets == (update_github.MANIFEST_ASSET,)


def test_preview_discovery_accepts_indexed_date_tags_and_orders_them():
    raw = _preview_page(
        [
            _release_item("v1.0.2-test.20261207"),
            _release_item("v1.0.2-test.20261207v2"),
            _release_item("v1.0.2-test.20261207v10"),
            _release_item("v1.0.2-test.20261208"),
        ]
    )
    releases, item_count, preview_count = update_github.parse_preview_release_page(
        raw
    )
    assert item_count == 4
    assert preview_count == 4
    assert {release.version for release in releases} == {
        "1.0.2-test.20261207",
        "1.0.2-test.20261207v2",
        "1.0.2-test.20261207v10",
        "1.0.2-test.20261208",
    }
    same_day = [
        release
        for release in releases
        if release.version.startswith("1.0.2-test.20261207")
    ]
    selected = update_github.select_preview_release(
        same_day, "1.0.2-test.20261207v2"
    )
    assert selected is not None
    assert selected.version == "1.0.2-test.20261207v10"
    selected = update_github.select_preview_release(same_day, "1.0.2-test.20261207")
    assert selected is not None
    assert selected.version == "1.0.2-test.20261207v10"
    selected = update_github.select_preview_release(
        releases, "1.0.2-test.20261207v99"
    )
    assert selected is not None
    assert selected.version == "1.0.2-test.20261208"


def _stable_item(tag, *, prerelease=False):
    return _release_item(tag, prerelease=prerelease, assets=True)


def test_stable_latest_release_remains_a_separate_stable_channel():
    release = update_github.parse_latest_release(
        _preview_page(_stable_item("v1.0.1")), "1.0.1-listening-test.3"
    )
    assert release.version == STABLE
    assert release.channel == "stable"

    with pytest.raises(ManifestError) as preview_tag:
        update_github.parse_latest_release(
            _preview_page(_stable_item("v1.0.1-test.20261208")), STABLE
        )
    assert preview_tag.value.code == "UPDATE_METADATA_INVALID"

    with pytest.raises(ManifestError) as prerelease_flag:
        update_github.parse_latest_release(
            _preview_page(_stable_item("v1.0.1", prerelease=True)), STABLE
        )
    assert prerelease_flag.value.code == "UPDATE_NO_RELEASE"

    with pytest.raises(ManifestError) as below:
        update_github.parse_latest_release(
            _preview_page(_stable_item("v1.0.1")), "1.0.2-test.1"
        )
    assert below.value.code == "UPDATE_STABLE_BELOW_INSTALLED"


def test_date_bearing_preview_blocks_stale_and_same_day_stable():
    # ``1.0.1-test.20261208`` must not be replaced by an older (or same-day)
    # stable ``v1.0.1`` even though SemVer sorts the stable above the preview.
    for published in (
        "2026-12-07T00:00:00Z",
        "2026-12-07T23:59:59Z",
        "2026-12-08T00:00:00Z",
        "2026-12-08T15:59:59Z",
        "2026-12-08T15:59:59+08:00",
    ):
        item = dict(_stable_item("v1.0.1"), published_at=published)
        with pytest.raises(ManifestError) as caught:
            update_github.parse_latest_release(
                _preview_page(item), NEW_PREVIEW
            )
        assert caught.value.code == "UPDATE_STABLE_BELOW_INSTALLED"


def test_date_bearing_preview_accepts_stable_on_a_later_shanghai_day():
    for published in ("2026-12-08T16:00:00Z", "2026-12-09T00:00:00+08:00"):
        item = dict(_stable_item("v1.0.1"), published_at=published)
        release = update_github.parse_latest_release(
            _preview_page(item), NEW_PREVIEW
        )
        assert release.version == STABLE
        assert release.channel == "stable"


def test_date_bearing_preview_rejects_missing_or_malformed_stable_date():
    base = _stable_item("v1.0.1")
    missing = dict(base)
    missing.pop("published_at", None)
    for item in (
        missing,
        dict(base, published_at=None),
        dict(base, published_at=""),
        dict(base, published_at="not-a-date"),
        dict(base, published_at="2026-12-08T16:00:00"),
    ):
        with pytest.raises(ManifestError) as caught:
            update_github.parse_latest_release(
                _preview_page(item), NEW_PREVIEW
            )
        assert caught.value.code == "UPDATE_STABLE_BELOW_INSTALLED"


def test_legacy_date_serial_preview_also_blocks_a_stale_stable():
    for current in (OLD_PREVIEW, "1.0.1-test.20261208"):
        item = dict(
            _stable_item("v1.0.1"), published_at="2026-12-07T00:00:00Z"
        )
        with pytest.raises(ManifestError) as caught:
            update_github.parse_latest_release(_preview_page(item), current)
        assert caught.value.code == "UPDATE_STABLE_BELOW_INSTALLED"


def test_stable_to_stable_and_short_serial_preview_keep_promotion():
    item = dict(_stable_item("v1.0.1"), published_at="2020-01-01T00:00:00Z")
    raw = _preview_page(item)
    assert update_github.parse_latest_release(raw, "1.0.0").version == STABLE
    for current in ("1.0.1-test.3", "1.0.1-listening-test.3"):
        assert (
            update_github.parse_latest_release(raw, current).version == STABLE
        )


def test_stale_stable_is_rejected_even_for_a_higher_base():
    stale = dict(_stable_item("v1.0.2"), published_at="2026-12-07T00:00:00Z")
    with pytest.raises(ManifestError) as caught:
        update_github.parse_latest_release(
            _preview_page(stale), NEW_PREVIEW
        )
    assert caught.value.code == "UPDATE_STABLE_BELOW_INSTALLED"
    fresh = dict(_stable_item("v1.0.2"), published_at="2026-12-09T00:00:00Z")
    assert (
        update_github.parse_latest_release(
            _preview_page(fresh), NEW_PREVIEW
        ).version
        == "1.0.2"
    )


def _signed_manifest(version, channel, tag, *, key_id="test-key"):
    payload = {
        "app_id": "kindergarten-manager-next",
        "channel": channel,
        "version": version,
        "build_id": BUILD_ID,
        "platform": "windows",
        "arch": "x64",
        "package_format": "pyinstaller-onedir-zip-v1",
        "package_root": "KindergartenManager",
        "executable": "KindergartenManager.exe",
        "package_url": (
            f"/{update_github.GITHUB_REPO}/releases/download/{tag}/"
            f"{update_github.PACKAGE_ASSET}"
        ),
        "package_size": 10,
        "package_sha256": "a" * 64,
        "database_revision": CURRENT_DB,
        "supported_source_revisions": [CURRENT_DB],
        "release_notes": "synthetic preview",
        "published_at": "2026-12-08T00:00:00Z",
    }
    envelope = {
        "schema_version": 1,
        "key_id": key_id,
        "payload": payload,
        "signature": base64.b64encode(KEY.sign(canonical_json(payload))).decode(
            "ascii"
        ),
    }
    return json.dumps(envelope, ensure_ascii=False).encode("utf-8")


def _preview_release(tag):
    releases, _, _ = update_github.parse_preview_release_page(
        _preview_page([_release_item(tag)])
    )
    assert len(releases) == 1
    return releases[0]


def test_signed_manifest_accepts_cross_spelling_binding():
    release = _preview_release("v1.0.1-listening-test.20261208")
    source = update_github.manifest_source(release, {"test-key": PUBLIC})
    manifest = parse_signed_manifest(
        _signed_manifest(NEW_PREVIEW, "preview", release.tag),
        source,
        "1.0.1-test.20261207",
        CURRENT_DB,
    )
    assert manifest.version == NEW_PREVIEW
    assert manifest.channel == "preview"
    update_github.validate_manifest_binding(manifest, release)

    stable = _preview_release("v1.0.1-test.20261208")
    source = update_github.manifest_source(stable, {"test-key": PUBLIC})
    manifest = parse_signed_manifest(
        _signed_manifest(OLD_PREVIEW, "preview", stable.tag),
        source,
        "1.0.1-listening-test.20261207",
        CURRENT_DB,
    )
    assert manifest.version == OLD_PREVIEW
    update_github.validate_manifest_binding(manifest, stable)


def test_signed_manifest_binds_indexed_date_preview_tag():
    release = _preview_release("v1.0.2-test.20261207v1")
    source = update_github.manifest_source(release, {"test-key": PUBLIC})
    manifest = parse_signed_manifest(
        _signed_manifest(
            "1.0.2-test.20261207v1", "preview", release.tag
        ),
        source,
        "1.0.2-test.20261207",
        CURRENT_DB,
    )
    assert manifest.version == DATE_INDEXED_PREVIEW
    update_github.validate_manifest_binding(manifest, release)
    update_github.validate_github_manifest_for_version(
        manifest, DATE_INDEXED_PREVIEW
    )


def test_signed_manifest_rejects_channel_mismatch():
    release = _preview_release("v1.0.1-test.20261208")
    source = update_github.manifest_source(release, {"test-key": PUBLIC})
    with pytest.raises(ManifestError) as wrong_channel:
        parse_signed_manifest(
            _signed_manifest(STABLE, "stable", release.tag),
            source,
            "1.0.1-test.20261207",
            CURRENT_DB,
        )
    assert wrong_channel.value.code == "UPDATE_METADATA_INVALID"

    stable_release = update_github.parse_latest_release(
        _preview_page(_stable_item("v1.0.1")), "1.0.0"
    )
    stable_source = update_github.manifest_source(
        stable_release, {"test-key": PUBLIC}
    )
    with pytest.raises(ManifestError) as preview_shape:
        parse_signed_manifest(
            _signed_manifest("1.0.1-test.20261208", "stable", "v1.0.1"),
            stable_source,
            "1.0.0",
            CURRENT_DB,
        )
    assert preview_shape.value.code == "UPDATE_METADATA_INVALID"


def test_github_manifest_binding_rejects_wrong_tag_and_channel():
    release = _preview_release("v1.0.1-listening-test.20261208")
    wrong_tag = SimpleNamespace(
        channel="preview",
        version=NEW_PREVIEW,
        package_url=update_github.expected_package_url(
            _preview_release("v1.0.1-test.20261208")
        ),
    )
    with pytest.raises(ManifestError) as caught:
        update_github.validate_manifest_binding(wrong_tag, release)
    assert caught.value.code == "UPDATE_METADATA_INVALID"

    wrong_channel = SimpleNamespace(
        channel="stable",
        version=OLD_PREVIEW,
        package_url=update_github.expected_package_url(release),
    )
    with pytest.raises(ManifestError):
        update_github.validate_manifest_binding(wrong_channel, release)

    allowed = SimpleNamespace(
        channel="preview",
        version=OLD_PREVIEW,
        package_url=update_github.expected_package_url(release),
    )
    update_github.validate_github_manifest_for_version(allowed, OLD_PREVIEW)
    update_github.validate_github_manifest_for_version(
        SimpleNamespace(
            channel="preview",
            version=OLD_PREVIEW,
            package_url=update_github.expected_package_url(
                _preview_release("v1.0.1-listening-test.20261208")
            ),
        ),
        OLD_PREVIEW,
    )
    with pytest.raises(ManifestError):
        update_github.validate_github_manifest_for_version(
            SimpleNamespace(
                channel="preview",
                version=NEW_PREVIEW,
                package_url=update_github.expected_package_url(release),
            ),
            NEW_PREVIEW,
        )


def _github_source(tag, channel):
    return update_trust.ReleaseSource(
        origin="https://github.com",
        metadata_path=(
            f"/{update_github.GITHUB_REPO}/releases/download/{tag}/"
            f"{update_github.MANIFEST_ASSET}"
        ),
        public_keys={"test-key": b"k" * 32},
        channel=channel,
        provider="github",
        github_repo=update_github.GITHUB_REPO,
        github_tag=tag,
        allowed_redirect_hosts=(update_github.GITHUB_ASSET_HOST,),
    )


@pytest.mark.parametrize(
    "tag",
    (
        "v1.0.1-test.20261208",
        "v1.0.1-listening-test.20261208",
        "v1.0.2-test.20261207v1",
        "1.0.2-test.20261207v10",
    ),
)
def test_github_release_source_accepts_preview_tags_only_on_preview(tag):
    _github_source(tag, "preview").validate()
    with pytest.raises(update_trust.ReleaseConfigError):
        _github_source(tag, "stable").validate()


def test_github_release_source_rejects_stable_or_malformed_tag_on_preview():
    with pytest.raises(update_trust.ReleaseConfigError):
        _github_source("v1.0.1", "preview").validate()
    for tag in (
        "v1.0.1-beta.1",
        "v1.0.1-preview.1",
        "v1.0.1-test.01",
        "v1.0.1-test.20261208\n",
        "v1.0.2-test.20261207v0",
        "v1.0.2-test.20261207v01",
        "v1.0.2-listening-test.20261207v1",
    ):
        with pytest.raises(update_trust.ReleaseConfigError):
            _github_source(tag, "preview").validate()


def _prompt_package(min_client, max_client):
    from app.local import prompt_package
    from app.local.prompt_bundles import PROMPT_BUNDLE_MANIFEST, canonical_json

    bundles = []
    for task_type in prompt_package.PACKAGE_TASK_TYPES:
        matches = [
            bundle
            for bundle in PROMPT_BUNDLE_MANIFEST
            if bundle["task_type"] == task_type
        ]
        latest = max(
            matches,
            key=lambda item: (
                int(item["contract_version"]),
                int(item["default_revision"]),
            ),
        )
        bundles.append(
            {
                "task_type": task_type,
                "contract_version": int(latest["contract_version"]),
                "default_revision": int(latest["default_revision"]),
                "guidance": dict(latest["guidance_defaults_json"]),
            }
        )
    payload = {"schema_version": 1, "bundles": bundles}
    payload_bytes = canonical_json(payload).encode("utf-8")
    document = {
        "format_version": 1,
        "release_sequence": 1,
        "published_at": "2026-12-08T00:00:00Z",
        "min_client_version": min_client,
        "max_client_version": max_client,
        "notes": "preview numbering",
        "key_id": "test-key",
        "payload_bytes": len(payload_bytes),
        "payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
        "payload": payload,
    }
    document["signature"] = base64.b64encode(
        KEY.sign(canonical_json(document).encode("utf-8"))
    ).decode("ascii")
    trust = prompt_package.PackageTrust(
        source_url="https://example.test/prompt-package.json",
        keys={"test-key": PUBLIC},
        client_version="0.1.0",
    )
    return canonical_json(document).encode("utf-8"), trust


def test_prompt_package_compatibility_spans_both_spellings():
    from app.local import prompt_package

    raw, trust = _prompt_package("0.0.1-test.1", "0.1.0-test.9")
    for client in (
        "0.1.0",
        "0.1.0-test.5",
        "0.1.0-listening-test.5",
        "0.1.0-test.20261107",
        "0.1.0-test.20261107v10",
    ):
        verified = prompt_package.verify_package(
            raw, trust, client_version=client
        )
        assert verified.release_sequence == 1

    raw, trust = _prompt_package(
        "0.1.0-test.20261201", "0.1.0-test.20261231v9"
    )
    assert prompt_package.verify_package(
        raw, trust, client_version="0.1.0"
    ).release_sequence == 1

    raw, trust = _prompt_package(
        "0.0.1-listening-test.1", "0.1.0-listening-test.9"
    )
    assert prompt_package.verify_package(
        raw, trust, client_version="0.1.0-test.5"
    ).release_sequence == 1
    assert prompt_package.verify_package(
        raw, trust, client_version="0.1.0-listening-test.5"
    ).release_sequence == 1

    # Prompt compatibility stays on its own 0.1.0 code line: the application
    # preview 1.0.1-test.N is outside a 0.1.x package range regardless of its
    # marker spelling, and the sequence number never widens the range.
    for client in (NEW_PREVIEW, OLD_PREVIEW):
        with pytest.raises(prompt_package.PromptPackageError) as caught:
            prompt_package.verify_package(raw, trust, client_version=client)
        assert caught.value.code == "PACKAGE_INCOMPATIBLE"

    with pytest.raises(prompt_package.PromptPackageError) as caught:
        prompt_package.verify_package(
            raw, trust, client_version="0.2.0-test.1"
        )
    assert caught.value.code == "PACKAGE_INCOMPATIBLE"


@pytest.mark.parametrize(
    "client",
    (
        "0.1.0-test.01",
        "0.1.0-test.1\n",
        "0.1.0-preview.1",
        "0.1.0-beta.1",
        "v0.1.0-test.1",
        "0.1.0-test.20261207v0",
        "0.1.0-test.20260230v1",
        "0.1.0-listening-test.20261207v1",
    ),
)
def test_prompt_package_rejects_malformed_client_markers(client):
    from app.local import prompt_package

    raw, trust = _prompt_package("0.1.0-test.1", "0.1.0-test.9")
    with pytest.raises(prompt_package.PromptPackageError) as caught:
        prompt_package.verify_package(raw, trust, client_version=client)
    assert caught.value.code == "PACKAGE_MANIFEST_INVALID"


def test_preview_grammar_matrix_matches_released_helpers():
    assert update_identity.preview_version_grammar("1.0.2-test.20261207v1") == "date_indexed"
    assert update_identity.preview_version_grammar("1.0.2-test.20261207") == "date"
    assert update_identity.preview_version_grammar("1.0.2-test.1") == "test"
    assert update_identity.preview_version_grammar("1.0.2-listening-test.20261207") == "listening"
    assert update_identity.preview_version_grammar("1.0.2") is None

    legacy = ("listening",)
    middle = ("listening", "test", "date")
    current = ("listening", "test", "date", "date_indexed")
    assert update_identity.helper_preview_capabilities("1.0.1") == legacy
    assert update_identity.helper_preview_capabilities("1.0.0") == legacy
    assert update_identity.helper_preview_capabilities("1.0.1-test.20261208") == middle
    assert update_identity.helper_preview_capabilities("1.0.2-test.20261207v1") == current
    assert update_identity.helper_preview_capabilities("1.0.2") == current
    assert update_identity.helper_preview_capabilities("1.0.3-test.20261208v1") == current
    assert update_identity.helper_preview_capabilities(None) is None
    assert update_identity.helper_preview_capabilities("not-a-version") is None
    # Stable and historical listening targets are never blocked.
    for helper in ("1.0.1", "1.0.1-test.20261208", None, "not-a-version"):
        assert update_install.helper_target_error(helper, "1.0.2") is None
        assert (
            update_install.helper_target_error(
                helper, "1.0.2-listening-test.20261208"
            )
            is None
        )

    # The 1.0.1 stable helper only knows listening-test.
    for target in (
        "1.0.2-test.1",
        "1.0.2-test.20261207",
        "1.0.2-test.20261207v1",
    ):
        assert (
            update_install.helper_target_error("1.0.1", target)
            == "UPDATE_INSTALL_HELPER_TOO_OLD"
        )
    # The 1.0.1-test.20261208 helper added test.N and eight-digit date, not vK.
    assert update_install.helper_target_error(
        "1.0.1-test.20261208", "1.0.2-test.1"
    ) is None
    assert update_install.helper_target_error(
        "1.0.1-test.20261208", "1.0.2-test.20261207"
    ) is None
    assert (
        update_install.helper_target_error(
            "1.0.1-test.20261208", "1.0.2-test.20261207v1"
        )
        == "UPDATE_INSTALL_HELPER_TOO_OLD"
    )

    # 1.0.2-test.20261207v1, 1.0.2 stable and the 12/8 preview accept all.
    for helper in ("1.0.2-test.20261207v1", "1.0.2", "1.0.3-test.20261208v1"):
        for target in (
            "1.0.2-test.1",
            "1.0.2-test.20261207",
            "1.0.2-test.20261207v1",
        ):
            assert update_install.helper_target_error(helper, target) is None

    # Unknown helpers are not refused by this local version gate.
    assert update_install.helper_target_error(
        None, "1.0.2-test.20261207v1"
    ) is None
    assert update_install.helper_target_error(
        "not-a-version", "1.0.2-test.20261207v1"
    ) is None


def test_runtime_helper_version_reader_has_no_build_tool_dependency():
    source = Path(build_version_info.__file__).read_text(encoding="utf-8")
    import_lines = [
        line.strip()
        for line in source.splitlines()
        if line.startswith(("import ", "from "))
    ]
    assert not any("pyinstaller" in line.lower() for line in import_lines)
    expected = (
        f"{sys.version_info.major}.{sys.version_info.minor}."
        f"{sys.version_info.micro}"
    )
    assert update_install._read_helper_version(sys.executable) == expected
