"""Native window title and runtime icon selection (channel-aware)."""

from pathlib import Path
from types import SimpleNamespace

import d1_main


def _identity(channel: str, version: str) -> SimpleNamespace:
    return SimpleNamespace(channel=channel, version=version)


def test_preview_window_title_has_preview_marker_and_real_version():
    assert d1_main._window_title(
        d1_main.PRODUCT_TITLE, _identity("preview", "1.0.4-test.20261212v1")
    ) == "幼儿园信息管理系统（预览版） 1.0.4-test.20261212v1"


def test_stable_window_title_has_no_channel_brackets():
    assert d1_main._window_title(
        d1_main.PRODUCT_TITLE, _identity("stable", "1.0.3")
    ) == "幼儿园信息管理系统 1.0.3"


def test_missing_or_unknown_identity_never_invents_a_version():
    assert (
        d1_main._window_title(d1_main.PRODUCT_TITLE, None)
        == d1_main.PRODUCT_TITLE
    )
    assert d1_main._window_title(
        d1_main.PRODUCT_TITLE,
        SimpleNamespace(channel="beta", version="1.0.3"),
    ) == d1_main.PRODUCT_TITLE
    assert d1_main._window_title(
        d1_main.PRODUCT_TITLE,
        SimpleNamespace(channel="preview", version=""),
    ) == d1_main.PRODUCT_TITLE
def test_dynamic_title_does_not_use_the_shown_blocking_setter():
    source = Path(d1_main.__file__).read_text(encoding="utf-8")
    assert "set_title" not in source
    assert "_apply_window_title" not in source
    assert source.count("PRODUCT_TITLE,") == 2


def test_preview_source_icon_uses_preview_artwork_and_falls_back(
    tmp_path, monkeypatch
):
    assets = tmp_path / "assets"
    assets.mkdir()
    stable_icon = assets / "app_icon.ico"
    stable_icon.write_bytes(b"stable")
    monkeypatch.setattr(d1_main.d0_paths, "APP_DIR", tmp_path)
    monkeypatch.setattr(d1_main.d0_paths, "is_frozen", lambda: False)
    assert d1_main._app_icon_path(_identity("stable", "1.0.3")) == str(
        stable_icon
    )
    assert d1_main._app_icon_path(
        _identity("preview", "1.0.4-test.20261212v1")
    ) == str(stable_icon)
    preview_icon = assets / "app_icon_preview.ico"
    preview_icon.write_bytes(b"preview")
    assert d1_main._app_icon_path(
        _identity("preview", "1.0.4-test.20261212v1")
    ) == str(preview_icon)


def test_frozen_runtime_uses_the_embedded_channel_icon(monkeypatch):
    monkeypatch.setattr(d1_main.d0_paths, "is_frozen", lambda: True)
    assert (
        d1_main._app_icon_path(
            _identity("preview", "1.0.4-test.20261212v1")
        )
        is None
    )
    assert d1_main._app_icon_path(_identity("stable", "1.0.3")) is None
