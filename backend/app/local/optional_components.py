"""Optional Windows installer components and their packaged registration.

The Windows setup offers exactly one optional component,
``nextcloud`` ("Nextcloud 文件备份与待办同步"), unchecked on a fresh install.
Registration artefacts live *outside* the application tree under
``<install root>/optional-components`` so an ordinary ZIP in-app update, which
replaces only ``<install root>/app``, keeps the teacher's choice:

- ``nextcloud-component.json`` is the real provider descriptor. It is installed
  by Inno only when the component task is selected, and removed only when that
  task is explicitly deselected. Its presence enables the two integrations:
  the Nextcloud WebDAV file backup target and the Nextcloud Tasks (CalDAV)
  two-way todo sync. No external Nextcloud client or server is installed.
- ``nextcloud-choice.json`` is a neutral choice record written on every
  install (enabled true/false). It never enables anything by itself; it only
  lets a legacy install distinguish an explicit deselection from no choice.

Resolution rules:

- descriptor present -> installed;
- no descriptor and an explicit deselected choice -> not installed;
- no descriptor and no choice -> legacy evidence decides: a pre-existing
  Nextcloud credential store or todo-sync setting row keeps working, so a
  standard app-only upgrade never breaks a configured teacher;
- a source (unfrozen) run stays enabled so development is unaffected.

Nothing here reads, writes, moves or deletes business data or credentials.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

COMPONENT_ID = "nextcloud"
COMPONENT_LABEL = "Nextcloud 文件备份与待办同步"
MARKER_DIR_NAME = "optional-components"
# The component registration is a real provider descriptor installed only
# when the teacher selects the component in the Windows setup.
REGISTRATION_FILE_NAME = "nextcloud-component.json"
# A neutral choice record separates "explicitly deselected" from "never
# chosen" for the legacy fallback; it never enables anything by itself.
CHOICE_FILE_NAME = "nextcloud-choice.json"
MARKER_VERSION = 1

INTEGRATIONS = (
    "nextcloud-file-backup",
    "nextcloud-tasks-caldav",
)

# Existing per-user stores that prove prior use of the component.
WEBDAV_STORE_DIR = "nextcloud-store"
WEBDAV_STORE_FILE = "nextcloud.json"
TODO_SYNC_STORE_DIR = "todo-sync-store"
TODO_SYNC_STORE_FILE = "nextcloud.json"

MAX_MARKER_BYTES = 8 * 1024


class OptionalComponentError(RuntimeError):
    """Controlled refusal with a stable public code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def default_marker_root() -> Path | None:
    """Install root of this frozen executable, or None when running source."""
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable)
    # <root>/app/KindergartenManager.exe or <root>/updater/*.exe
    if exe.parent.name in ("app", "updater") and exe.parent.parent.name:
        return exe.parent.parent
    return None


def marker_root(runtime) -> Path | None:
    """Marker root for this runtime: injected first, otherwise the install root."""
    injected = getattr(runtime, "optional_component_root", None)
    if injected is not None:
        return Path(injected)
    return default_marker_root()


def registration_path(runtime) -> Path | None:
    """Path of the selected-only provider descriptor, or None in source runs."""
    root = marker_root(runtime)
    if root is None:
        return None
    return root / MARKER_DIR_NAME / REGISTRATION_FILE_NAME


def choice_path(runtime) -> Path | None:
    """Path of the neutral choice record written by the installer."""
    root = marker_root(runtime)
    if root is None:
        return None
    return root / MARKER_DIR_NAME / CHOICE_FILE_NAME


def _read_json(path: Path | None) -> dict | None:
    """Parse one small JSON object; None when absent/unreadable/foreign."""
    if path is None:
        return None
    try:
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            raw = handle.read(MAX_MARKER_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_MARKER_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("version") != MARKER_VERSION:
        return None
    if data.get("component") != COMPONENT_ID:
        return None
    return data


def _read_registration(runtime) -> dict | None:
    """The real installed provider descriptor, or None when not installed."""
    data = _read_json(registration_path(runtime))
    if data is None:
        return None
    if data.get("kind") != "optional-provider":
        return None
    integrations = data.get("integrations")
    if not isinstance(integrations, list) or not integrations:
        return None
    return data


def _read_choice(runtime) -> dict | None:
    """The neutral installer choice record (never enables anything)."""
    data = _read_json(choice_path(runtime))
    if data is None:
        return None
    if not isinstance(data.get("enabled"), bool):
        return None
    return data


def _credential_evidence(runtime) -> bool:
    """True when a pre-existing Nextcloud credential store proves prior use."""
    root = getattr(runtime, "credential_root", None)
    if root is None:
        return False
    base = Path(root)
    for directory, name in (
        (WEBDAV_STORE_DIR, WEBDAV_STORE_FILE),
        (TODO_SYNC_STORE_DIR, TODO_SYNC_STORE_FILE),
    ):
        try:
            if (base / directory / name).is_file():
                return True
        except OSError:
            continue
    return False


def _setting_evidence(runtime) -> bool:
    """True when this database already carries a todo-sync setting row."""
    factory = getattr(runtime, "session", None)
    if not callable(factory):
        return False
    try:
        from sqlalchemy import select

        from app.local.todo_sync_models import LocalTodoSyncSetting

        session = factory()
        try:
            row = session.scalars(select(LocalTodoSyncSetting).limit(1)).first()
        finally:
            session.close()
        return row is not None
    except Exception:  # noqa: BLE001 - evidence probe never breaks startup
        return False

def _cached(runtime) -> dict | None:
    return getattr(runtime, "_nextcloud_component_state", None)


def nextcloud_component(runtime) -> dict:
    """Display-safe component state for one runtime.

    Keys: ``component``, ``label``, ``installed``, ``reason``, ``legacy`` and
    ``integrations``.  Never returns a path, URL or credential.
    """
    if runtime is None:
        return {
            "component": COMPONENT_ID,
            "label": COMPONENT_LABEL,
            "installed": False,
            "reason": "no_runtime",
            "legacy": False,
            "integrations": [],
        }
    cached = _cached(runtime)
    if cached is not None:
        return dict(cached)
    if registration_path(runtime) is None:
        # Source/developer run: the component is always available.
        state = {
            "component": COMPONENT_ID,
            "label": COMPONENT_LABEL,
            "installed": True,
            "reason": "source",
            "legacy": False,
            "integrations": list(INTEGRATIONS),
        }
    elif _read_registration(runtime) is not None:
        state = {
            "component": COMPONENT_ID,
            "label": COMPONENT_LABEL,
            "installed": True,
            "reason": "selected",
            "legacy": False,
            "integrations": list(INTEGRATIONS),
        }
    else:
        choice = _read_choice(runtime)
        if choice is not None and choice["enabled"] is False:
            state = {
                "component": COMPONENT_ID,
                "label": COMPONENT_LABEL,
                "installed": False,
                "reason": "deselected",
                "legacy": False,
                "integrations": [],
            }
        else:
            legacy = _credential_evidence(runtime) or _setting_evidence(runtime)
            state = {
                "component": COMPONENT_ID,
                "label": COMPONENT_LABEL,
                "installed": legacy,
                "reason": "legacy" if legacy else "not_installed",
                "legacy": legacy,
                "integrations": list(INTEGRATIONS) if legacy else [],
            }
    try:
        setattr(runtime, "_nextcloud_component_state", dict(state))
    except Exception:  # noqa: BLE001 - caching is best effort only
        pass
    return state


def nextcloud_installed(runtime) -> bool:
    return bool(nextcloud_component(runtime)["installed"])


def reset_cache(runtime) -> None:
    """Forget the cached state (used after an in-app component change)."""
    try:
        delattr(runtime, "_nextcloud_component_state")
    except Exception:  # noqa: BLE001 - absent cache is fine
        pass


__all__ = [
    "CHOICE_FILE_NAME",
    "COMPONENT_ID",
    "COMPONENT_LABEL",
    "INTEGRATIONS",
    "MARKER_DIR_NAME",
    "MARKER_VERSION",
    "OptionalComponentError",
    "REGISTRATION_FILE_NAME",
    "choice_path",
    "default_marker_root",
    "marker_root",
    "nextcloud_component",
    "nextcloud_installed",
    "registration_path",
    "reset_cache",
]
