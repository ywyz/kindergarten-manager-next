"""Refresh this application's own desktop/Start-menu shortcut icon.

The installer creates the shortcuts once.  After an in-place update the old
installer (which cannot run the new application's helper code) has already
replaced the program directory, so an existing shortcut may still point at a
replaced executable and the shell keeps showing its cached icon.  The new
application must therefore heal its *own* shortcuts on first start.

Rules, all deliberately narrow:

* only shortcuts whose target resolves to this installation's executable are
  touched — a shortcut to anything else, or one whose target no longer exists
  and cannot be attributed to this install, is left completely alone;
* a shortcut the teacher did not create is never invented: no shortcut is
  created, only existing ones are refreshed;
* every other property (arguments, working directory, description, hotkey,
  window style) is preserved verbatim, so a teacher's custom ``--data`` path
  or extra flag survives;
* the icon is re-pointed at the current executable, and the shell is told
  about that one file via ``SHChangeNotify`` — never a global icon-cache
  purge or a reboot of Explorer.

The module is pure ``ctypes``/COM against the shell; it never reads business
data and never touches a credential.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Shell link interface identifiers (documented, stable).
CLSID_ShellLink = "{00021401-0000-0000-C000-000000000046}"
IID_IShellLinkW = "{000214F9-0000-0000-C000-000000000046}"
IID_IPersistFile = "{0000010B-0000-0000-C000-000000000046}"

CLSCTX_INPROC_SERVER = 1
COINIT_APARTMENTTHREADED = 0x2
RPC_E_CHANGED_MODE = 0x80010106
STGM_READ = 0
SHCNE_UPDATEITEM = 0x00002000
SHCNF_PATHW = 0x0005
SW_SHOWNORMAL = 1

PRODUCT_NAME = "幼儿园信息管理系统"
PREVIEW_TITLE_SUFFIX = "（预览版）"
STABLE_LEGACY_SUFFIX = "（正式版）"

_SLGP_ITEMIDLIST = 0
_SLGP_PATH = 2


class ShortcutError(RuntimeError):
    """A controlled shortcut refusal with a stable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ShortcutOutcome:
    path: str
    action: str  # "refreshed" | "unchanged" | "skipped" | "failed"
    code: str | None = None


# ---------------------------------------------------------------------------
# COM plumbing (ctypes only; pywin32 is not a dependency of this build)
# ---------------------------------------------------------------------------


def _guid_bytes(text: str) -> bytes:
    body = text.strip("{}")
    parts = body.split("-")
    if len(parts) != 5:
        raise ShortcutError("SHORTCUT_GUID_INVALID", "快捷方式接口标识不合法")
    data1, data2, data3, data4, data5 = parts
    return (
        struct.pack("<IHH", int(data1, 16), int(data2, 16), int(data3, 16))
        + bytes.fromhex(data4)
        + bytes.fromhex(data5)
    )


def _guid_structure(text: str):
    """A real ``GUID`` record for byref marshaling into COM."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    raw = _guid_bytes(text)
    data1, data2, data3 = struct.unpack("<IHH", raw[:8])
    value = GUID()
    value.Data1 = data1
    value.Data2 = data2
    value.Data3 = data3
    for index, byte in enumerate(raw[8:]):
        value.Data4[index] = byte
    return value


def _com_available() -> bool:
    return os.name == "nt"


def _ole32():
    import ctypes

    return ctypes.WinDLL("ole32")


def _shell32():
    import ctypes

    return ctypes.WinDLL("shell32")


def _hresult32(value: int) -> int:
    """Normalize a ctypes ``c_long`` HRESULT to its unsigned 32-bit value."""
    return int(value) & 0xFFFFFFFF


class _ComApartment:
    """Initialize one STA, tolerating an already-initialized apartment."""

    def __init__(self) -> None:
        self._needs_uninit = False

    def __enter__(self) -> "_ComApartment":
        raw = _ole32().CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        hr = _hresult32(raw)
        if hr == RPC_E_CHANGED_MODE:
            # Another apartment model is already active on this thread; COM is
            # usable, but this call did not acquire an initialization and must
            # not uninitialize it on exit.
            self._needs_uninit = False
            return self
        if hr not in (0, 1):
            raise ShortcutError(
                "SHORTCUT_COM_UNAVAILABLE", "无法初始化 Windows 快捷方式组件"
            )
        self._needs_uninit = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._needs_uninit:
            try:
                _ole32().CoUninitialize()
            except Exception:  # noqa: BLE001 - teardown never masks a result
                pass


def _create_shell_link():
    """CoCreateInstance(CLSID_ShellLink) and return its IShellLinkW pointer."""
    import ctypes
    from ctypes import wintypes

    ole32 = _ole32()
    ole32.CoCreateInstance.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    clsid = _guid_structure(CLSID_ShellLink)
    iid = _guid_structure(IID_IShellLinkW)
    pointer = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(clsid),
        None,
        CLSCTX_INPROC_SERVER,
        ctypes.byref(iid),
        ctypes.byref(pointer),
    )
    if hr != 0 or not pointer.value:
        raise ShortcutError(
            "SHORTCUT_COM_UNAVAILABLE", "无法创建 Windows 快捷方式组件"
        )
    return pointer


def _method(pointer, index: int, restype, argtypes):
    """Bind ``pointer``'s vtable entry ``index`` as a callable.

    ``argtypes`` lists only the *declared* parameters.  The implicit ``this``
    pointer is prepended here, so the returned callable takes ``pointer`` as
    its first argument and then exactly ``argtypes``.
    """
    import ctypes

    vtable = ctypes.cast(
        ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0],
        ctypes.POINTER(ctypes.c_void_p),
    )
    prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return prototype(vtable[index])


def _release(pointer) -> None:
    if not pointer or not pointer.value:
        return
    try:
        import ctypes

        _method(pointer, 2, ctypes.c_ulong, [])(pointer)
    except Exception:  # noqa: BLE001 - releasing never masks a result
        pass


def _persist_file(pointer):
    import ctypes

    iid = _guid_structure(IID_IPersistFile)
    target = ctypes.c_void_p()
    query = _method(
        pointer,
        0,
        ctypes.c_long,
        [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
    )
    hr = query(pointer, ctypes.byref(iid), ctypes.byref(target))
    if hr != 0 or not target.value:
        raise ShortcutError(
            "SHORTCUT_COM_UNAVAILABLE", "快捷方式不支持文件持久化"
        )
    return target


def _link_get_path(pointer) -> str:
    """``IShellLinkW::GetPath`` with a NULL ``WIN32_FIND_DATAW``.

    The find-data parameter is optional; NULL is the documented way to ask
    only for the path.  A fixed-size byte buffer is not a substitute for that
    structure and must never be passed here.
    """
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    get_path = _method(
        pointer,
        3,
        ctypes.c_long,
        [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint],
    )
    hr = get_path(pointer, buffer, len(buffer), None, _SLGP_PATH)
    if hr != 0:
        return ""
    return buffer.value


def _link_get_arguments(pointer) -> str:
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    get_args = _method(
        pointer,
        5,
        ctypes.c_long,
        [ctypes.c_wchar_p, ctypes.c_int],
    )
    if get_args(pointer, buffer, len(buffer)) != 0:
        return ""
    return buffer.value


def _link_set_path(pointer, value: str) -> None:
    import ctypes

    set_path = _method(
        pointer, 20, ctypes.c_long, [ctypes.c_wchar_p]
    )
    if set_path(pointer, value) != 0:
        raise ShortcutError("SHORTCUT_WRITE_FAILED", "无法更新快捷方式目标")


def _link_set_icon(pointer, executable: str, index: int = 0) -> None:
    import ctypes

    set_icon = _method(
        pointer,
        17,
        ctypes.c_long,
        [ctypes.c_wchar_p, ctypes.c_int],
    )
    if set_icon(pointer, executable, index) != 0:
        raise ShortcutError("SHORTCUT_WRITE_FAILED", "无法更新快捷方式图标")


def _notify_shell(path: Path) -> None:
    """Ask the shell to re-read exactly this one shortcut file."""
    import ctypes

    try:
        notify = _shell32().SHChangeNotify
        notify.argtypes = [
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
        ]
        notify.restype = None
        notify(SHCNE_UPDATEITEM, SHCNF_PATHW, str(path), None)
    except Exception:  # noqa: BLE001 - notification is best effort
        pass


def _redirected_desktop_path() -> Path | None:
    """``HKCU\\...\\User Shell Folders\\Desktop`` when it leaves the profile."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer"
            r"\User Shell Folders",
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "Desktop")
    except Exception:  # noqa: BLE001 - absent key is simply not redirected
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(os.path.expandvars(value.strip()))
    return candidate if candidate.is_absolute() else None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _candidate_shortcuts(user_profile: Path) -> Iterable[Path]:
    """Existing shortcut files where an installer would have created them."""
    # Only the Start-menu tree is recursive: Inno places its shortcut inside
    # an application subfolder. Desktop roots stay shallow so an unrelated
    # OneDrive tree is not walked at every startup.
    roots: list[tuple[Path, bool]] = []
    programs = os.environ.get("APPDATA")
    if programs:
        roots.append(
            (
                Path(programs)
                / "Microsoft"
                / "Windows"
                / "Start Menu"
                / "Programs",
                True,
            )
        )
    roots.extend(
        [
            (user_profile / "Desktop", False),
            (user_profile / "OneDrive" / "Desktop", False),
        ]
    )
    redirected = _redirected_desktop_path()
    if redirected is not None:
        roots.append((redirected, False))
    seen: set[str] = set()
    for root, recursive in roots:
        try:
            if not root.is_dir():
                continue
            key = os.path.normcase(os.path.abspath(str(root)))
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        try:
            entries = list(root.rglob("*.lnk") if recursive else root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.suffix.lower() == ".lnk" and entry.is_file():
                yield entry


def _same_executable(shortcut_target: str, executable: Path) -> bool:
    if not shortcut_target:
        return False
    try:
        if os.path.normcase(os.path.realpath(shortcut_target)) == os.path.normcase(
            os.path.realpath(str(executable))
        ):
            return True
    except (OSError, TypeError, ValueError):
        return False
    # A differently-spelled path to the same file (8.3 name, case, link) is
    # still our own shortcut.
    try:
        return os.path.samefile(shortcut_target, str(executable))
    except (OSError, ValueError):
        return False


def _shortcut_names(
    channel: str | None, product_name: str
) -> tuple[str | None, tuple[str, ...]]:
    """Return ``(current_name, legacy_names)`` for this channel only."""
    if channel == "preview":
        return (
            f"{product_name}{PREVIEW_TITLE_SUFFIX}",
            (product_name,),
        )
    if channel == "stable":
        return (
            product_name,
            (f"{product_name}{STABLE_LEGACY_SUFFIX}",),
        )
    return None, ()


def _read_shortcut_target(path: Path) -> str:
    """Read one shortcut's target without modifying it; '' when unreadable."""
    if not _com_available():
        return ""
    with _ComApartment():
        return _read_shortcut_target_in_apartment(path)


def _read_shortcut_target_in_apartment(path: Path) -> str:
    link = None
    persist = None
    try:
        link = _create_shell_link()
        persist = _persist_file(link)
        import ctypes

        load = _method(
            persist, 5, ctypes.c_long, [ctypes.c_wchar_p, ctypes.c_uint]
        )
        if load(persist, str(path), STGM_READ) != 0:
            return ""
        return _link_get_path(link)
    except Exception:  # noqa: BLE001 - an unreadable shortcut is not ours
        return ""
    finally:
        _release(persist)
        _release(link)


def _migration_destination(
    path: Path, current_name: str | None, legacy_names: tuple[str, ...]
) -> Path | None:
    """A same-folder rename target only for this channel's old default name."""
    if current_name is None or path.stem not in legacy_names:
        return None
    return path.with_name(f"{current_name}.lnk")


def refresh_own_shortcuts(
    executable: str | Path,
    *,
    user_profile: str | Path | None = None,
    icon: str | Path | None = None,
    candidates: Iterable[Path] | None = None,
    channel: str | None = None,
    product_name: str = PRODUCT_NAME,
) -> list[ShortcutOutcome]:
    """Refresh this install's shortcuts and migrate this channel's old names.

    ``executable`` is the currently running program; only shortcuts whose
    target is exactly that file are touched. A shortcut is renamed in place
    only when its file name is one of this channel's previous default names
    and the destination does not already exist. A conflicting destination is
    never overwritten; the existing shortcut is still icon-refreshed under its
    old name. ``candidates`` overrides discovery (synthetic verification).
    """
    if not _com_available():
        return [
            ShortcutOutcome(path="", action="skipped", code="SHORTCUT_NOT_WINDOWS")
        ]
    target = Path(executable)
    if not target.is_file():
        raise ShortcutError("SHORTCUT_EXE_MISSING", "当前程序文件不存在")
    icon_source = Path(icon) if icon is not None else target
    profile = Path(user_profile) if user_profile is not None else Path.home()
    paths = list(candidates) if candidates is not None else list(
        _candidate_shortcuts(profile)
    )
    current_name, legacy_names = _shortcut_names(channel, product_name)
    outcomes: list[ShortcutOutcome] = []
    with _ComApartment():
        for candidate in paths:
            path = Path(candidate)
            destination = _migration_destination(
                path, current_name, legacy_names
            )
            conflict = destination is not None and destination.exists()
            if destination is not None and not conflict:
                if _same_executable(_read_shortcut_target(path), target):
                    try:
                        path.rename(destination)
                    except OSError:
                        conflict = True
                    else:
                        _notify_shell(path)
                        result = _refresh_one(destination, target, icon_source)
                        outcomes.append(
                            ShortcutOutcome(
                                str(destination), "migrated", result.code
                            )
                        )
                        continue
            result = _refresh_one(path, target, icon_source)
            if conflict and result.action in ("refreshed", "unchanged"):
                result = ShortcutOutcome(
                    result.path, result.action, "SHORTCUT_NAME_CONFLICT"
                )
            outcomes.append(result)
    return outcomes


def _link_get_icon(pointer) -> tuple[str, int]:
    """``IShellLinkW::GetIconLocation`` (vtable slot 16)."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    index = ctypes.c_int(0)
    get_icon = _method(
        pointer,
        16,
        ctypes.c_long,
        [ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)],
    )
    if get_icon(pointer, buffer, len(buffer), ctypes.byref(index)) != 0:
        return "", 0
    return buffer.value, int(index.value)


def _icon_matches(current: tuple[str, int], icon: Path) -> bool:
    path, index = current
    if index != 0 or not path:
        return False
    try:
        return os.path.normcase(os.path.realpath(path)) == os.path.normcase(
            os.path.realpath(str(icon))
        )
    except (OSError, TypeError, ValueError):
        return False


def _refresh_one(path: Path, executable: Path, icon: Path) -> ShortcutOutcome:
    link = None
    persist = None
    try:
        link = _create_shell_link()
        persist = _persist_file(link)
        import ctypes

        load = _method(
            persist, 5, ctypes.c_long, [ctypes.c_wchar_p, ctypes.c_uint]
        )
        if load(persist, str(path), STGM_READ) != 0:
            return ShortcutOutcome(str(path), "skipped", "SHORTCUT_UNREADABLE")
        target = _link_get_path(link)
        if not _same_executable(target, executable):
            # Never retarget or re-icon a shortcut that belongs to something
            # else; its arguments are never inspected or rewritten either.
            return ShortcutOutcome(
                str(path), "skipped", "SHORTCUT_FOREIGN_TARGET"
            )
        if _icon_matches(_link_get_icon(link), icon):
            return ShortcutOutcome(str(path), "unchanged", None)
        # The target already is the current executable, so only the icon
        # location changes; arguments and every other property are untouched.
        _link_set_icon(link, str(icon))
        save = _method(
            persist, 6, ctypes.c_long, [ctypes.c_wchar_p, ctypes.c_int]
        )
        if save(persist, str(path), 1) != 0:
            return ShortcutOutcome(str(path), "failed", "SHORTCUT_WRITE_FAILED")
        _notify_shell(path)
        return ShortcutOutcome(str(path), "refreshed", None)
    except ShortcutError as exc:
        return ShortcutOutcome(str(path), "failed", exc.code)
    except Exception:  # noqa: BLE001 - one bad shortcut never blocks startup
        return ShortcutOutcome(str(path), "failed", "SHORTCUT_REFRESH_FAILED")
    finally:
        _release(persist)
        _release(link)


def startup_refresh(
    executable: str | Path,
    *,
    channel: str | None = None,
    product_name: str = PRODUCT_NAME,
) -> list[ShortcutOutcome]:
    """The startup entry point: never raises, never blocks the application."""
    try:
        return refresh_own_shortcuts(
            executable, channel=channel, product_name=product_name
        )
    except Exception:  # noqa: BLE001 - startup must proceed regardless
        return []


__all__ = [
    "ShortcutError",
    "ShortcutOutcome",
    "refresh_own_shortcuts",
    "startup_refresh",
]
