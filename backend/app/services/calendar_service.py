"""Calendar default inputs, week numbering and snapshot construction.

The default working-day input is the pinned ``chinese_calendar`` package.
Administrator exceptions override the default; years the library does not
cover produce ``unknown`` defaults instead of guessed workdays.  The official
published 2027 schedule is embedded because the pinned package stops at 2026;
other uncovered years and registered test providers keep their own semantics.

The library is imported lazily so the rest of the application works before
the dependency is installed; only term/calendar builders need it. A provider
registry lets deterministic fixtures replace the real library in tests
(fixtures control only the library input; transactions remain real MySQL).
"""

from datetime import date, timedelta
from typing import Protocol

# States used on persisted calendar days.
TEACHING = "teaching"
NON_TEACHING = "non_teaching"
UNKNOWN = "unknown"
OUTSIDE_TERM = "outside_term"

# ---------------------------------------------------------------------------
# Official 2027 mainland-China holiday schedule
# ---------------------------------------------------------------------------
# The pinned chinesecalendar 1.11.0 distribution stops at 2026 and raises
# NotImplementedError for 2027.  The State Council schedule published on
# 2026-11-05 covers 2027; embed only that one year so unknown years stay
# unknown.  Source:
# https://chinajob.mohrss.gov.cn/h5/c/2026-11-09/635850.shtml
#
# Holidays:
#   New Year          2027-01-01 .. 2027-01-03
#   Spring Festival   2027-02-05 .. 2027-02-13
#   Qingming          2027-04-03 .. 2027-04-05
#   Labour Day        2027-05-01 .. 2027-05-05
#   Dragon Boat       2027-06-09
#   Mid-Autumn        2027-09-15
#   National Day      2027-10-01 .. 2027-10-07
# Weekend make-up workdays:
#   2027-01-31, 2027-02-14, 2027-05-08, 2027-09-26, 2027-10-09
# Every other Monday-Friday is a workday; other weekends are rest days.
_OFFICIAL_2027_HOLIDAYS = frozenset(
    {
        *(
            date(2027, 1, 1) + timedelta(days=offset)
            for offset in range(3)
        ),
        *(
            date(2027, 2, 5) + timedelta(days=offset)
            for offset in range(9)
        ),
        *(
            date(2027, 4, 3) + timedelta(days=offset)
            for offset in range(3)
        ),
        *(
            date(2027, 5, 1) + timedelta(days=offset)
            for offset in range(5)
        ),
        date(2027, 6, 9),
        date(2027, 9, 15),
        *(
            date(2027, 10, 1) + timedelta(days=offset)
            for offset in range(7)
        ),
    }
)
_OFFICIAL_2027_MAKEUP_WORKDAYS = frozenset(
    {
        date(2027, 1, 31),
        date(2027, 2, 14),
        date(2027, 5, 8),
        date(2027, 9, 26),
        date(2027, 10, 9),
    }
)
def official_2027_state(day: date) -> str | None:
    """Return the official 2027 state, or ``None`` outside that year.

    The schedule is an official published input, not a guess.  Callers must
    still apply their own coverage policy (the real pinned library only, never
    a registered fixture provider).
    """
    if day.year != 2027:
        return None
    if day in _OFFICIAL_2027_MAKEUP_WORKDAYS:
        return TEACHING
    if day in _OFFICIAL_2027_HOLIDAYS:
        return NON_TEACHING
    return TEACHING if day.isoweekday() <= 5 else NON_TEACHING


class CalendarLibraryError(Exception):
    """General (non-coverage) failure of the default calendar library."""


class CalendarInputProvider(Protocol):
    def is_workday(self, day: date) -> bool: ...


# ---------------------------------------------------------------------------
# Provider registry
# ---------------------------------------------------------------------------

_provider: CalendarInputProvider | None = None
_provider_version: str | None = None


def register_provider(provider: CalendarInputProvider, version: str) -> None:
    """Install a deterministic provider (tests/fixtures)."""
    global _provider, _provider_version
    _provider = provider
    _provider_version = version


def reset_provider() -> None:
    global _provider, _provider_version
    _provider = None
    _provider_version = None


def provider_registered() -> bool:
    """True when a deterministic test/fixture provider is active.

    Registered providers keep full control of the library input: the official
    2027 fallback never bypasses them, including when they report a year as
    uncovered.
    """
    return _provider is not None


def library_version() -> str:
    """Return the version string of the active library input.

    Uses the registered provider if present; otherwise reads the installed
    ``chinesecalendar`` distribution version without importing the package.
    """
    if _provider_version is not None:
        return _provider_version
    try:
        from importlib.metadata import PackageNotFoundError, version

        return version("chinesecalendar")
    except (ImportError, PackageNotFoundError):
        return "unavailable"


def real_library_available() -> bool:
    """True only when no fixture is active and the real package can import.

    Used by the persisted-data repair so a missing or broken real library is
    never mistaken for an uncovered year that may be filled from the embedded
    official schedule.
    """
    if _provider is not None:
        return False
    try:
        import chinese_calendar  # noqa: F401, PLC0415
    except Exception:  # noqa: BLE001 - unavailable/broken is not a coverage gap
        return False
    return True


def _load_library():
    if _provider is not None:
        return _provider
    try:
        import chinese_calendar as cc  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise CalendarLibraryError("default calendar library is not installed") from exc
    return cc


def is_library_workday(day: date) -> bool:
    """Return the library's workday judgement for one day.

    Coverage gaps raise ``NotImplementedError`` (the library signals missing
    years this way); general runtime failures raise CalendarLibraryError.
    """
    lib = _load_library()
    try:
        if hasattr(lib, "is_workday"):
            return bool(lib.is_workday(day))
        return not bool(lib.is_holiday(day))
    except NotImplementedError:
        raise
    except Exception as exc:  # general library failure, not a coverage gap
        raise CalendarLibraryError(str(exc)) from exc


def default_state(day: date) -> tuple[str, str]:
    """Return ``(base_state, library_version)`` for a single date.

    The pinned ``chinesecalendar`` 1.11.0 only covers through 2026.  When the
    real library reports that 2027 is not covered, use the official published
    schedule for that year while keeping the pinned library version.  Any other
    uncovered year stays ``unknown``; a registered fixture provider is never
    bypassed, and general library failures still propagate as
    ``CalendarLibraryError``.
    """
    version = library_version()
    try:
        workday = is_library_workday(day)
    except NotImplementedError:
        if not provider_registered():
            official = official_2027_state(day)
            if official is not None:
                return official, version
        return UNKNOWN, version
    return (TEACHING if workday else NON_TEACHING), version


# ---------------------------------------------------------------------------
# Pure week numbering
# ---------------------------------------------------------------------------


def week_anchor(start_date: date) -> date:
    """Monday of the week containing the term start date."""
    return start_date - timedelta(days=start_date.isoweekday() - 1)


def week_info(start_date: date, day: date) -> tuple[int, date, int]:
    """Return ``(week_number, week_start, weekday)`` for ``day``.

    Week 1 is the week containing the term start. Holidays do not break
    numbering, cross-year dates keep counting, and make-up workdays belong to
    their actual calendar week.
    """
    anchor = week_anchor(start_date)
    delta = (day - anchor).days
    week_number = delta // 7 + 1
    week_start = anchor + timedelta(days=7 * (week_number - 1))
    weekday = day.isoweekday()
    return week_number, week_start, weekday


# ---------------------------------------------------------------------------
# Range helpers
# ---------------------------------------------------------------------------


def iter_dates(start: date, end: date):
    current = start
    while current <= end:
        yield current
        if current == end:
            # Avoid the overflow that ``current + timedelta(days=1)`` would
            # raise after yielding date.max (endpoints are inclusive).
            return
        current += timedelta(days=1)


def validate_range(start: date, end: date, *, max_days: int) -> int:
    if start > end:
        raise ValueError("start_date must be <= end_date")
    count = (end - start).days + 1
    if count > max_days:
        raise ValueError(f"range exceeds {max_days} days")
    return count


def ranges_overlap(
    start_a: date, end_a: date, start_b: date, end_b: date
) -> bool:
    """Closed-interval overlap; sharing an endpoint counts as overlap (P1)."""
    return start_a <= end_b and start_b <= end_a
