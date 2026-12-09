"""D3-U application identity and release-build configuration.

The stable identity is deliberately separate from the daily-plan content
version and the database migration revision. Source runs use a deterministic
UUID build id; release builds replace ``build_identity.json`` with the actual
build id and release configuration.
"""

from __future__ import annotations

import json
import re
import sys
import uuid
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

APP_ID = "kindergarten-manager-next"
APP_NAME = "KindergartenManager"
CHANNEL = "stable"
APP_VERSION = "1.0.2"
PACKAGE_FORMAT = "pyinstaller-onedir-zip-v1"
PLATFORM = "windows"
ARCH = "x64"
PYTHON_VERSION = "3.14.10"

# Source runs are not updatable. A UUID keeps the type/format identical to a
# release build without pretending this checkout is a released package.
SOURCE_BUILD_ID = str(
    uuid.uuid5(uuid.NAMESPACE_URL, f"{APP_ID}:{APP_VERSION}:source")
)
# ASCII-only full matches: ``\d``/``$`` would admit non-ASCII digits and a
# trailing newline, which are not release versions.
_BASE_RE = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
_SEMVER_RE = re.compile(_BASE_RE)
# Date-bearing preview: ``test.YYYYMMDD`` with an optional ``vK`` index
# (positive decimal, no leading zero).  The day must be a real calendar date.
_DATE_PREVIEW_RE = re.compile(
    _BASE_RE + r"-test\.([0-9]{4})([0-9]{2})([0-9]{2})(?:v([1-9][0-9]*))?"
)
# Legacy serial spellings.  ``listening-test`` never takes the new ``v``
# suffix; a legacy 8-digit serial that is a real date still counts as
# date-bearing for ordering and stable-channel staleness.
_PREVIEW_RE = re.compile(
    _BASE_RE + r"-(?:listening-)?test\.(0|[1-9][0-9]*)"
)


@dataclass(frozen=True)
class _PreviewVersion:
    base: tuple[int, int, int]
    release_date: date | None
    date_index: int
    serial: int


def _calendar_date(year: str, month: str, day: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def _parse_preview(value: str) -> _PreviewVersion | None:
    match = _DATE_PREVIEW_RE.fullmatch(value)
    if match is not None:
        release_date = _calendar_date(
            match.group(4), match.group(5), match.group(6)
        )
        if release_date is not None:
            index = match.group(7)
            try:
                date_index = int(index) if index is not None else 0
            except ValueError:
                return None
            return _PreviewVersion(
                base=(
                    int(match.group(1)),
                    int(match.group(2)),
                    int(match.group(3)),
                ),
                release_date=release_date,
                date_index=date_index,
                serial=0,
            )
        if match.group(7) is not None:
            # A v-suffixed value must be a real calendar date; the legacy
            # serial grammar never carries the new suffix.
            return None
    match = _PREVIEW_RE.fullmatch(value)
    if match is None:
        return None
    serial_text = match.group(4)
    try:
        serial = int(serial_text)
    except ValueError:
        return None
    release_date = None
    if len(serial_text) == 8:
        release_date = _calendar_date(
            serial_text[:4], serial_text[4:6], serial_text[6:]
        )
    return _PreviewVersion(
        base=(int(match.group(1)), int(match.group(2)), int(match.group(3))),
        release_date=release_date,
        date_index=0,
        serial=serial,
    )


@dataclass(frozen=True)
class AppIdentity:
    app_id: str
    app_name: str
    channel: str
    version: str
    build_id: str
    package_format: str
    platform: str
    arch: str
    python: str
    database_revision: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_preview_version(value: object) -> bool:
    """True for date-bearing and legacy preview spellings.

    Accepted previews are ``X.Y.Z-test.YYYYMMDD`` (optionally ``vK``),
    ``X.Y.Z-test.N`` and historical ``X.Y.Z-listening-test.N``.  The legacy
    ``listening-test`` spelling never accepts the ``vK`` suffix.
    """
    return isinstance(value, str) and _parse_preview(value) is not None


def preview_version_date(value: object) -> date | None:
    """Return the calendar day of a date-bearing preview, else ``None``."""
    if not isinstance(value, str):
        return None
    parsed = _parse_preview(value)
    return parsed.release_date if parsed is not None else None


def preview_version_grammar(value: object) -> str | None:
    """Return the preview spelling family for one release version.

    ``listening`` is ``X.Y.Z-listening-test...``; ``test`` is the short
    ``X.Y.Z-test.N``; ``date`` is ``X.Y.Z-test.YYYYMMDD``; ``date_indexed``
    adds the ``vK`` suffix.  ``None`` means stable or invalid.
    """
    if not isinstance(value, str):
        return None
    parsed = _parse_preview(value)
    if parsed is None:
        return None
    if "-listening-test." in value:
        return "listening"
    if parsed.release_date is not None:
        return "date_indexed" if parsed.date_index > 0 else "date"
    return "test"


def helper_preview_capabilities(
    helper_version: object,
) -> tuple[str, ...] | None:
    """Return the preview grammars one installed helper can parse.

    Evidence from the released frozen helpers:

    - stable 1.0.1 and older: ``listening`` only;
    - the 1.0.1-test.20261208 helper: ``listening``, ``test`` and
      eight-digit ``date`` without a ``vK`` suffix;
    - 1.0.2-test.20261207v1, 1.0.2 stable and the 12/8 preview helper:
      all current grammars including ``date_indexed``.

    ``None`` means the version is unreadable/unknown.  Callers must not turn
    that into a refusal: the helper's own signed-manifest verification remains
    authoritative when there is no evidence of an incompatible grammar.
    """
    try:
        base = version_key(helper_version)[0]
    except (TypeError, ValueError):
        return None
    if base >= (1, 0, 2):
        return ("listening", "test", "date", "date_indexed")
    grammar = preview_version_grammar(helper_version)
    if grammar == "date_indexed":
        # A helper that shipped a vK name necessarily contains that parser.
        return ("listening", "test", "date", "date_indexed")
    if grammar in ("test", "date"):
        return ("listening", "test", "date")
    return ("listening",)


def helper_supports_target_version(
    helper_version: object, target_version: object
) -> bool | None:
    """Whether that helper can parse the target grammar.

    ``None`` means unknown/unreadable and is deliberately not a refusal.
    Stable and historical ``listening`` targets are never blocked.
    """
    capabilities = helper_preview_capabilities(helper_version)
    if capabilities is None:
        return None
    grammar = preview_version_grammar(target_version)
    if grammar is None or grammar == "listening":
        return True
    return grammar in capabilities


def version_key(value: object) -> tuple[tuple[int, int, int], int, object]:
    """Sortable stable/preview key without changing SemVer precedence.

    A stable ``X.Y.Z`` sorts above every preview of the same base and below
    the next base version.  Date-bearing previews compare by calendar day and
    then by ``vK`` (suffix-free before ``v1``, ``v10`` above ``v2``); legacy
    short serials keep one numeric sequence across both spellings.
    """
    if not isinstance(value, str):
        raise ValueError("版本必须是字符串")
    match = _SEMVER_RE.fullmatch(value)
    if match is not None:
        return (
            (int(match.group(1)), int(match.group(2)), int(match.group(3))),
            1,
            0,
        )
    parsed = _parse_preview(value)
    if parsed is None:
        raise ValueError("版本不是正式版或预览版形状")
    if parsed.release_date is not None:
        day = (
            parsed.release_date.year * 10000
            + parsed.release_date.month * 100
            + parsed.release_date.day
        )
        return (parsed.base, 0, (1, day, parsed.date_index))
    return (parsed.base, 0, (0, parsed.serial))


def _identity_path() -> Path:
    # Kept lazy to avoid importing desktop path helpers in pure tests.
    import d1_paths

    return d1_paths.package_root() / "build_identity.json"


def _valid_packaged_identity(
    values: dict[str, str], database_revision: str
) -> bool:
    if values.get("app_id") != APP_ID:
        return False
    if values.get("app_name") != APP_NAME:
        return False
    channel = values.get("channel")
    if channel not in ("stable", "preview"):
        return False
    if values.get("package_format") != PACKAGE_FORMAT:
        return False
    if values.get("platform") != PLATFORM or values.get("arch") != ARCH:
        return False
    if values.get("python") != PYTHON_VERSION:
        return False
    try:
        version = values.get("version", "")
        version_key(version)
    except ValueError:
        return False
    if is_preview_version(version) != (channel == "preview"):
        return False
    try:
        if str(uuid.UUID(values.get("build_id", ""))) != values.get(
            "build_id", ""
        ).lower():
            return False
    except (ValueError, AttributeError):
        return False
    revision = values.get("database_revision", "")
    if not revision:
        return False
    if database_revision and revision != database_revision:
        return False
    return True


def load_app_identity(
    database_revision: str = "",
    *,
    path: str | Path | None = None,
    require_packaged: bool | None = None,
) -> AppIdentity | None:
    """Load the packaged identity or return the explicit source identity.

    A frozen package with a missing/damaged ``build_identity.json`` returns
    ``None``; it must never silently become a source identity.
    """
    if require_packaged is None:
        require_packaged = bool(getattr(sys, "frozen", False))
    candidate = Path(path) if path is not None else _identity_path()
    if candidate.is_file():
        try:
            from update_manifest import strict_json_loads

            data = strict_json_loads(candidate.read_bytes(), package=True)
        except Exception:  # noqa: BLE001 - invalid identity is a refusal
            data = None
        if isinstance(data, dict):
            values = {
                "app_id": data.get("app_id"),
                "app_name": data.get("app_name"),
                "channel": data.get("channel"),
                "version": data.get("version"),
                "build_id": data.get("build_id"),
                "package_format": data.get("package_format"),
                "platform": data.get("platform"),
                "arch": data.get("arch"),
                "python": data.get("python"),
                "database_revision": data.get("database_revision"),
            }
            if all(isinstance(value, str) and value for value in values.values()):
                if _valid_packaged_identity(values, database_revision):
                    return AppIdentity(**values)
    if require_packaged:
        return None
    return AppIdentity(
        app_id=APP_ID,
        app_name=APP_NAME,
        channel=CHANNEL,
        version=APP_VERSION,
        build_id=SOURCE_BUILD_ID,
        package_format=PACKAGE_FORMAT,
        platform=PLATFORM,
        arch=ARCH,
        python=PYTHON_VERSION,
        database_revision=database_revision,
    )
