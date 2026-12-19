"""Managed update paths, separate from the data and credential roots.

The stable and signed-preview installers allow a user-selected application
root and use distinct Inno AppIds.  The application and updater therefore
resolve the *registered* install root for their own channel instead of assuming
one fixed directory.  Raw paths and reparse/safety attributes are checked
before any ``resolve`` so a junction or alias cannot hide a different root.
The legacy fixed stable root ``KindergartenManager`` remains accepted; an
arbitrary copied directory is never trusted.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "KindergartenManager"
APP_DIR_NAME = APP_NAME
UPDATES_DIR_NAME = "updates"
STAGING_DIR_NAME = "staging"
PROGRAMS_DIR_NAME = "Programs"
DEFAULT_INSTALL_ROOT_NAME = "KindergartenManagerSignedPreview"
LEGACY_INSTALL_ROOT_NAMES = ("KindergartenManager",)
STABLE_UNINSTALL_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    r"\{D3E6F1A2-7B4C-4D8E-A1F9-5C2B8E6D4A70}_is1"
)
PREVIEW_UNINSTALL_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    r"\{FD74C3C8-0EEB-4C88-9E7D-3F3042CFF823}_is1"
)
# Compatibility alias for existing callers/tests that inspect the preview key.
UNINSTALL_KEY = PREVIEW_UNINSTALL_KEY
UNINSTALL_KEYS = (STABLE_UNINSTALL_KEY, PREVIEW_UNINSTALL_KEY)

CHANNEL_UNINSTALL_KEYS = {
    "stable": STABLE_UNINSTALL_KEY,
    "preview": PREVIEW_UNINSTALL_KEY,
}
# One atomic record written by the Inno installer at ssDone via
# RegWriteStringValue.  It is separate from Inno's own uninstall bookkeeping
# and never relies on registry key/file mtimes.
INSTALL_COMPLETION_RECORD = "KGMInstallCompletedRecord"
_INSTALL_COMPLETION_PREFIX = "KGM1"


def parse_install_completion_record(
    record: object, channel: str
) -> dict[str, object] | None:
    """Strictly parse one atomic ``KGM1|version|build|channel|low:high`` record."""
    if channel not in CHANNEL_UNINSTALL_KEYS:
        return None
    if not isinstance(record, str) or not record:
        return None
    parts = record.split("|")
    if len(parts) != 5 or parts[0] != _INSTALL_COMPLETION_PREFIX:
        return None
    version, build_id, record_channel, filetime_parts = parts[1:]
    if not version or not build_id or not record_channel:
        return None
    if record_channel != channel:
        return None
    split = filetime_parts.split(":")
    if len(split) != 2:
        return None
    if not all(
        part.isascii() and part.isdigit() and len(part) <= 10 for part in split
    ):
        return None
    low, high = int(split[0]), int(split[1])
    if low > 0xFFFFFFFF or high > 0xFFFFFFFF:
        return None
    filetime = (high << 32) | low
    if filetime <= 0:
        return None
    return {
        "channel": record_channel,
        "version": version,
        "build_id": build_id,
        "completed_filetime": filetime,
    }


def parse_install_completion_values(
    values: dict[str, object], channel: str
) -> dict[str, object] | None:
    """Parse one raw HKCU uninstall-key completion snapshot strictly."""
    if channel not in CHANNEL_UNINSTALL_KEYS or not isinstance(values, dict):
        return None
    for name in (
        "InstallLocation",
        "DisplayVersion",
        "Comments",
        INSTALL_COMPLETION_RECORD,
    ):
        value = values.get(name)
        if not isinstance(value, str) or not value:
            return None
    record = parse_install_completion_record(
        values[INSTALL_COMPLETION_RECORD], channel
    )
    if record is None:
        return None
    return {
        **record,
        "install_location": values["InstallLocation"],
        "display_version": values["DisplayVersion"],
        "comments": values["Comments"],
    }


def read_install_completion_proof(channel: str) -> dict[str, object] | None:
    """Read this channel's independent completed full-install marker.

    Missing, malformed, partial or unreadable records return ``None``; the
    caller must not treat mere file/version existence as proof.
    """
    key = CHANNEL_UNINSTALL_KEYS.get(channel)
    if key is None or os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows
        return None
    views = (0,)
    for attribute in ("KEY_WOW64_64KEY", "KEY_WOW64_32KEY"):
        value = getattr(winreg, attribute, 0)
        if value and value not in views:
            views = views + (value,)
    for view in views:
        values: dict[str, object] = {}
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                key,
                0,
                winreg.KEY_READ | view,
            ) as handle:
                for name in (
                    "InstallLocation",
                    "DisplayVersion",
                    "Comments",
                    INSTALL_COMPLETION_RECORD,
                ):
                    try:
                        value, _kind = winreg.QueryValueEx(handle, name)
                    except OSError:
                        values = {}
                        break
                    values[name] = value
        except OSError:
            continue
        if not values:
            continue
        proof = parse_install_completion_values(values, channel)
        if proof is not None:
            return proof
    return None


def _local_appdata() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    return Path(value) if value else Path.home() / "AppData" / "Local"


def _programs_root() -> Path:
    return _local_appdata() / PROGRAMS_DIR_NAME


def programs_root() -> Path:
    """Public fixed per-user ``Programs`` parent (no trust by itself)."""
    return _programs_root()


def raw_path(value: str | Path) -> Path:
    """Absolute path without resolving links or aliases."""
    return Path(os.path.abspath(os.fspath(value)))


def same_path(left: str | Path, right: str | Path) -> bool:
    """Raw, case-normalized equality; never treats a link target as equal."""
    return os.path.normcase(str(raw_path(left))) == os.path.normcase(
        str(raw_path(right))
    )


def is_safe_existing(path: str | Path) -> bool:
    """True only when the raw path and ancestors are link-free and exist."""
    raw = raw_path(path)
    try:
        from update_fs import ensure_safe_path

        ensure_safe_path(raw)
    except Exception:  # noqa: BLE001 - any attribute/open failure is a refusal
        return False
    return raw.exists()


def _safe_exists(path: Path) -> bool:
    return is_safe_existing(path)


def _has_app(root: Path) -> bool:
    app = raw_path(root) / "app"
    return _safe_exists(app) and _safe_exists(app / f"{APP_NAME}.exe")


def _read_uninstall_location(key: str) -> Path | None:
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows
        return None
    views = (0,)
    for attribute in ("KEY_WOW64_64KEY", "KEY_WOW64_32KEY"):
        value = getattr(winreg, attribute, 0)
        if value and value not in views:
            views = views + (value,)
    for view in views:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                key,
                0,
                winreg.KEY_READ | view,
            ) as handle:
                value, _kind = winreg.QueryValueEx(handle, "InstallLocation")
        except OSError:
            continue
        if not isinstance(value, str):
            continue
        text = value.strip().strip('"')
        if not text or not Path(text).is_absolute():
            continue
        candidate = raw_path(text)
        if _has_app(candidate):
            return candidate
    return None


def _executable_install_root() -> Path | None:
    """The managed root of this frozen app/helper executable, if any."""
    import sys

    if not getattr(sys, "frozen", False):
        return None
    exe = raw_path(sys.executable)
    if exe.name == "KindergartenManager.exe" and exe.parent.name == "app":
        return exe.parent.parent
    if (
        exe.name == "KindergartenManagerUpdater.exe"
        and exe.parent.name == "updater"
    ):
        return exe.parent.parent
    return None


def _registered_locations() -> list[Path]:
    locations: list[Path] = []
    for key in UNINSTALL_KEYS:
        candidate = _read_uninstall_location(key)
        if candidate is not None and not any(
            same_path(candidate, current) for current in locations
        ):
            locations.append(candidate)
    return locations


def _registered_location() -> Path | None:
    """Return this executable's registered root, else the first registered one.

    Stable and signed-preview installations intentionally use separate AppIds.
    Reading both keys keeps custom installs resolvable for each channel, while
    an executable/helper always prefers the root that contains itself.
    """
    locations = _registered_locations()
    if not locations:
        return None
    own_root = _executable_install_root()
    if own_root is not None:
        for candidate in locations:
            if same_path(candidate, own_root):
                return candidate
    return locations[0]


def registered_install_root() -> Path | None:
    """Return the HKCU-registered root only when its managed app entry exists."""
    return _registered_location()


def _fixed_roots() -> list[Path]:
    return [
        raw_path(programs_root() / name)
        for name in (DEFAULT_INSTALL_ROOT_NAME, *LEGACY_INSTALL_ROOT_NAMES)
    ]


def resolve_install_root(app_dir: str | Path | None = None) -> Path | None:
    """Resolve the actual install root for this application entry.

    Raw ancestor/self safety is checked first; the raw app directory must equal
    a registered or fixed legacy ``root/app`` before that root is returned.
    Other preview registrations cannot take over the stable legacy path.
    """
    if app_dir is not None:
        app = raw_path(app_dir)
        if not _safe_exists(app):
            return None
    else:
        app = None
    candidates: list[Path] = []
    registered = _registered_location()
    if registered is not None:
        candidates.append(registered)
    candidates.extend(_fixed_roots())
    for root in candidates:
        if not _has_app(root):
            continue
        if app is None:
            return root
        if same_path(root / "app", app):
            return root
    return None


def _fallback_install_root() -> Path:
    registered = _registered_location()
    if registered is not None:
        return registered
    for candidate in _fixed_roots():
        if _has_app(candidate):
            return candidate
    return raw_path(programs_root() / DEFAULT_INSTALL_ROOT_NAME)


def neutral_staging_root() -> Path:
    """A discovery-only staging location that is not tied to another install."""
    return raw_path(_local_appdata() / APP_NAME / UPDATES_DIR_NAME / STAGING_DIR_NAME)


def install_root() -> Path:
    return _fallback_install_root()


def updates_root() -> Path:
    return install_root() / UPDATES_DIR_NAME


def staging_root() -> Path:
    return updates_root() / STAGING_DIR_NAME


def install_app_dir() -> Path:
    return install_root() / "app"


def updater_dir() -> Path:
    """Stable helper location adjacent to, never inside, the app directory."""
    return install_root() / "updater"


def updater_exe() -> Path:
    return updater_dir() / "KindergartenManagerUpdater.exe"


def managed_layout(root: str | Path) -> tuple[Path, Path, Path, Path]:
    """Return ``(install, app, helper, staging)`` for one managed raw root."""
    install = raw_path(root)
    return (
        install,
        install / "app",
        install / "updater" / "KindergartenManagerUpdater.exe",
        install / UPDATES_DIR_NAME / STAGING_DIR_NAME,
    )
