"""Shortcut refresh and channel-name migration tests (real Windows links)."""

import ctypes
import os
import threading

import pytest

import shortcut_refresh

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Windows shell links are required"
)

PRODUCT = "幼儿园信息管理系统"


def _create_shortcut(path, target):
    link = shortcut_refresh._create_shell_link()
    persist = shortcut_refresh._persist_file(link)
    try:
        shortcut_refresh._link_set_path(link, str(target))
        shortcut_refresh._link_set_icon(link, str(target))
        save = shortcut_refresh._method(
            persist, 6, ctypes.c_long, [ctypes.c_wchar_p, ctypes.c_int]
        )
        assert save(persist, str(path), 1) == 0
    finally:
        shortcut_refresh._release(persist)
        shortcut_refresh._release(link)


def _make_shortcut(path, target):
    with shortcut_refresh._ComApartment():
        _create_shortcut(path, target)


def _exe(tmp_path, name="KindergartenManager.exe"):
    target = tmp_path / name
    target.write_bytes(b"synthetic executable")
    return target


def _refresh(executable, candidates, channel, product=PRODUCT):
    return shortcut_refresh.refresh_own_shortcuts(
        executable,
        candidates=candidates,
        channel=channel,
        product_name=product,
    )

def test_signed_rpc_changed_mode_is_tolerated_without_uninit(monkeypatch):
    calls = []

    class FakeOle:
        def CoInitializeEx(self, *args):
            return -2147417850

        def CoUninitialize(self):
            calls.append(1)

    monkeypatch.setattr(shortcut_refresh, "_ole32", lambda: FakeOle())
    with shortcut_refresh._ComApartment() as apartment:
        assert apartment._needs_uninit is False
    assert calls == []


@pytest.mark.parametrize("value", [0, 1])
def test_successful_com_initialization_is_balanced(monkeypatch, value):
    calls = []

    class FakeOle:
        def CoInitializeEx(self, *args):
            return value

        def CoUninitialize(self):
            calls.append(1)

    monkeypatch.setattr(shortcut_refresh, "_ole32", lambda: FakeOle())
    with shortcut_refresh._ComApartment() as apartment:
        assert apartment._needs_uninit is True
    assert calls == [1]


@pytest.mark.parametrize("value", [-2147467259, -2147024891])
def test_other_hresults_are_rejected_without_uninit(monkeypatch, value):
    calls = []

    class FakeOle:
        def CoInitializeEx(self, *args):
            return value

        def CoUninitialize(self):
            calls.append(1)

    monkeypatch.setattr(shortcut_refresh, "_ole32", lambda: FakeOle())
    with pytest.raises(shortcut_refresh.ShortcutError) as caught:
        with shortcut_refresh._ComApartment():
            pass
    assert caught.value.code == "SHORTCUT_COM_UNAVAILABLE"
    assert calls == []


def test_preview_old_default_name_is_migrated(tmp_path):
    exe = _exe(tmp_path)
    old = tmp_path / f"{PRODUCT}.lnk"
    _make_shortcut(old, exe)
    outcomes = _refresh(exe, [old], "preview")
    new = tmp_path / f"{PRODUCT}（预览版）.lnk"
    assert not old.exists()
    assert new.is_file()
    assert shortcut_refresh._read_shortcut_target(new) == str(exe)
    assert outcomes[0].path == str(new)
    assert outcomes[0].action == "migrated"


def test_stable_formal_bracket_is_migrated_to_plain_name(tmp_path):
    exe = _exe(tmp_path)
    old = tmp_path / f"{PRODUCT}（正式版）.lnk"
    _make_shortcut(old, exe)
    outcomes = _refresh(exe, [old], "stable")
    new = tmp_path / f"{PRODUCT}.lnk"
    assert not old.exists()
    assert new.is_file()
    assert "（" not in new.stem
    assert shortcut_refresh._read_shortcut_target(new) == str(exe)
    assert outcomes[0].path == str(new)
    assert outcomes[0].action == "migrated"


def test_existing_destination_is_never_overwritten(tmp_path):
    exe = _exe(tmp_path)
    foreign = _exe(tmp_path, "Other.exe")
    old = tmp_path / f"{PRODUCT}.lnk"
    destination = tmp_path / f"{PRODUCT}（预览版）.lnk"
    _make_shortcut(old, exe)
    _make_shortcut(destination, foreign)
    before = destination.read_bytes()
    outcomes = _refresh(exe, [old], "preview")
    assert old.is_file()
    assert destination.read_bytes() == before
    assert shortcut_refresh._read_shortcut_target(destination) == str(foreign)
    assert outcomes[0].path == str(old)
    assert outcomes[0].code == "SHORTCUT_NAME_CONFLICT"


def test_foreign_target_with_our_old_name_is_not_renamed(tmp_path):
    exe = _exe(tmp_path)
    foreign = _exe(tmp_path, "Other.exe")
    old = tmp_path / f"{PRODUCT}.lnk"
    _make_shortcut(old, foreign)
    outcomes = _refresh(exe, [old], "preview")
    assert old.is_file()
    assert not (tmp_path / f"{PRODUCT}（预览版）.lnk").exists()
    assert outcomes[0].path == str(old)
    assert outcomes[0].code == "SHORTCUT_FOREIGN_TARGET"


def test_other_channel_target_is_not_migrated_by_preview(tmp_path):
    preview_exe = _exe(tmp_path, "Preview.exe")
    stable_exe = _exe(tmp_path, "Stable.exe")
    stable_link = tmp_path / f"{PRODUCT}.lnk"
    _make_shortcut(stable_link, stable_exe)
    outcomes = _refresh(preview_exe, [stable_link], "preview")
    assert stable_link.is_file()
    assert not (tmp_path / f"{PRODUCT}（预览版）.lnk").exists()
    assert shortcut_refresh._read_shortcut_target(stable_link) == str(
        stable_exe
    )
    assert outcomes[0].code == "SHORTCUT_FOREIGN_TARGET"


def test_custom_shortcut_name_is_only_refreshed(tmp_path):
    exe = _exe(tmp_path)
    custom = tmp_path / "我的班级工作台.lnk"
    _make_shortcut(custom, exe)
    outcomes = _refresh(exe, [custom], "preview")
    assert custom.is_file()
    assert outcomes[0].path == str(custom)
    assert outcomes[0].action in ("unchanged", "refreshed")

def test_nested_start_menu_shortcut_is_discovered_and_migrated(
    tmp_path, monkeypatch
):
    exe = _exe(tmp_path)
    appdata = tmp_path / "appdata"
    folder = (
        appdata
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "幼儿园信息管理系统"
    )
    folder.mkdir(parents=True)
    old = folder / f"{PRODUCT}.lnk"
    _make_shortcut(old, exe)
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setattr(
        shortcut_refresh, "_redirected_desktop_path", lambda: None
    )
    candidates = list(shortcut_refresh._candidate_shortcuts(tmp_path))
    assert old in candidates
    outcomes = _refresh(exe, candidates, "preview")
    new = folder / f"{PRODUCT}（预览版）.lnk"
    assert not old.exists()
    assert new.is_file()
    assert outcomes[0].path == str(new)
    assert outcomes[0].action == "migrated"
def test_real_mta_thread_tolerates_existing_apartment(tmp_path):
    errors = []
    observed = {}

    def worker():
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        ole32.CoInitializeEx.restype = ctypes.c_long
        initialized = False
        try:
            hr = shortcut_refresh._hresult32(
                ole32.CoInitializeEx(None, 0)
            )
            assert hr in (0, 1), hr
            initialized = True
            exe = _exe(tmp_path)
            old = tmp_path / f"{PRODUCT}.lnk"
            with shortcut_refresh._ComApartment() as apartment:
                assert apartment._needs_uninit is False
                _create_shortcut(old, exe)
            outcomes = _refresh(exe, [old], "preview")
            new = tmp_path / f"{PRODUCT}（预览版）.lnk"
            observed["target"] = shortcut_refresh._read_shortcut_target(new)
            observed["expected"] = str(exe)
            observed["action"] = outcomes[0].action
        except BaseException as exc:  # noqa: BLE001 - report to main thread
            errors.append(exc)
        finally:
            if initialized:
                ole32.CoUninitialize()

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    assert errors == []
    assert observed["action"] == "migrated"
    assert observed["target"] == observed["expected"]