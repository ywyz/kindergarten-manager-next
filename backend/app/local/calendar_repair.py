"""Fill the official 2027 gap by appending local calendar/weekly revisions.

The pinned ``chinesecalendar`` 1.11.0 covers only through 2026.  New terms
already receive the official 2027 input through ``calendar_service``; this
module repairs databases written before that input existed.  Existing calendar
revisions and weekly contents are immutable: the repair appends a complete new
calendar revision, moves the term's current pointer, and appends a new current
weekly draft only for weeks whose calendar day states actually change.

Only the real installed library's uncovered 2027 days are filled.  Registered
fixture providers, general library failures, other uncovered years and already
repaired data remain untouched.  The whole repair is one transaction; a failure
rolls it back so the original database stays readable and a later start can
retry.  Teacher overrides, draft history, confirmations and operation receipts
are never rewritten.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from app.ids import new_opaque_id
from app.local.base import utc_now
from app.local.errors import LocalStorageError
from app.local.models import (
    LocalCalendarDay,
    LocalCalendarRevision,
    LocalSettings,
    LocalTerm,
    LocalWeeklyPlan,
    LocalWeeklyPlanContent,
)
from app.local.tx import begin_immediate, rollback
from app.services import calendar_service as cal

_2027_START = date(2027, 1, 1)
_2027_END = date(2027, 12, 31)


@dataclass(frozen=True)
class CalendarRepairResult:
    """Small, content-free summary for startup diagnostics/tests."""

    revisions: int = 0
    days: int = 0
    drafts: int = 0


def _noop() -> CalendarRepairResult:
    return CalendarRepairResult()


def _append_calendar_revision(
    session: Session,
    *,
    term: LocalTerm,
    current: LocalCalendarRevision,
    version: str,
) -> tuple[LocalCalendarRevision, dict[date, str], int]:
    """Append one complete revision and return changed effective days."""
    old_rows = {
        row.date: row
        for row in session.scalars(
            select(LocalCalendarDay).where(
                LocalCalendarDay.revision_id == current.id
            )
        ).all()
    }
    next_no = (
        session.scalar(
            select(func.max(LocalCalendarRevision.revision_no)).where(
                LocalCalendarRevision.term_id == term.id
            )
        )
        or 0
    ) + 1
    revision = LocalCalendarRevision(
        id=new_opaque_id(),
        term_id=term.id,
        revision_no=next_no,
        library_version=current.library_version,
        created_by=current.created_by,
        created_at=utc_now(),
    )
    session.add(revision)
    session.flush()

    repaired: dict[date, str] = {}
    payloads: list[dict] = []
    for day in cal.iter_dates(term.start_date, term.end_date):
        old = old_rows.get(day)
        if old is None:
            raise LocalStorageError("当前日历修订缺少完整日期")
        base_state = old.base_state
        effective_state = old.effective_state
        if (
            old.base_state == cal.UNKNOWN
            and day.year == 2027
            and old.base_library_version == version
        ):
            official = cal.official_2027_state(day)
            if official is not None:
                base_state = official
                effective_state = old.override_state or official
                if effective_state != old.effective_state:
                    repaired[day] = effective_state
        payloads.append(
            {
                "revision_id": revision.id,
                "date": day,
                "base_state": base_state,
                "base_library_version": old.base_library_version,
                "override_state": old.override_state,
                "override_reason": old.override_reason,
                "effective_state": effective_state,
            }
        )
    session.execute(insert(LocalCalendarDay), payloads)
    term.current_calendar_revision_id = revision.id
    term.updated_at = utc_now()
    session.flush()
    return revision, repaired, len(payloads)


def _refresh_affected_plan(
    session: Session,
    *,
    plan: LocalWeeklyPlan,
    term: LocalTerm,
    revision: LocalCalendarRevision,
    repaired: dict[date, str],
    config_version: int,
) -> bool:
    """Append one current draft when this plan's week state actually changes."""
    from app.local import weekly_plan_content, weekly_plan_service
    from app.local import weekly_plan_sources

    content = session.get(
        LocalWeeklyPlanContent, plan.current_draft_id, populate_existing=True
    )
    if (
        content is None
        or content.weekly_plan_id != plan.id
        or content.version != plan.current_draft_version
    ):
        return False
    data = content.content_json
    basis = data.get("calendar_basis") if isinstance(data, dict) else None
    if not isinstance(basis, dict) or not isinstance(basis.get("days"), list):
        return False
    basis_by_date = {
        item.get("date"): item
        for item in basis["days"]
        if isinstance(item, dict)
    }
    affected = False
    for day, state in repaired.items():
        basis_day = basis_by_date.get(day.isoformat())
        if basis_day is None:
            continue
        expected = "teaching" if state == cal.TEACHING else "rest"
        if basis_day.get("day_state") != expected:
            affected = True
            break
    if not affected:
        return False

    snapshot = weekly_plan_sources.load_source_snapshot(
        session,
        profile_id=plan.profile_id,
        class_id=plan.class_id,
        term_id=plan.term_id,
        week_anchor_date=plan.week_anchor_date,
        calendar_revision_id=revision.id,
        term_start=term.start_date,
        term_end=term.end_date,
        week_number=plan.week_number_snapshot,
        header=plan.header_json,
        config_version=config_version,
        include_sources=True,
    )
    refreshed = weekly_plan_content.refresh_content(content.content_json, snapshot)
    target = refreshed["content"]
    target_hash = weekly_plan_content.content_hash(target)
    if target_hash == content.content_hash:
        return False
    weekly_plan_service._insert_content(
        session,
        plan=plan,
        version=content.version + 1,
        content=target,
        editor_profile_id=content.editor_profile_id,
        now=utc_now(),
    )
    return True


def repair_current_calendars(runtime) -> CalendarRepairResult:
    """Append calendar/draft revisions once; safe to call on every startup."""
    if cal.provider_registered() or not cal.real_library_available():
        return _noop()
    version = cal.library_version()
    if version == "unavailable":
        return _noop()

    session = runtime.session()
    try:
        begin_immediate(session)
        settings = session.get(LocalSettings, "singleton")
        config_version = settings.config_version if settings is not None else 1
        revisions = 0
        days = 0
        drafts = 0
        for term in session.scalars(
            select(LocalTerm).order_by(LocalTerm.start_date, LocalTerm.id)
        ).all():
            revision_id = term.current_calendar_revision_id
            if revision_id is None:
                continue
            current = session.get(LocalCalendarRevision, revision_id)
            if current is None or current.term_id != term.id:
                continue
            unknown_rows = session.scalars(
                select(LocalCalendarDay).where(
                    LocalCalendarDay.revision_id == current.id,
                    LocalCalendarDay.base_state == cal.UNKNOWN,
                    LocalCalendarDay.date >= _2027_START,
                    LocalCalendarDay.date <= _2027_END,
                )
            ).all()
            if not any(
                row.base_library_version == version
                and cal.official_2027_state(row.date) is not None
                for row in unknown_rows
            ):
                continue
            appended, repaired, appended_days = _append_calendar_revision(
                session,
                term=term,
                current=current,
                version=version,
            )
            revisions += 1
            days += appended_days
            plans = session.scalars(
                select(LocalWeeklyPlan).where(
                    LocalWeeklyPlan.term_id == term.id
                )
            ).all()
            for plan in plans:
                if _refresh_affected_plan(
                    session,
                    plan=plan,
                    term=term,
                    revision=appended,
                    repaired=repaired,
                    config_version=config_version,
                ):
                    drafts += 1
        session.commit()
        return CalendarRepairResult(
            revisions=revisions,
            days=days,
            drafts=drafts,
        )
    except BaseException:
        rollback(session)
        raise
    finally:
        session.close()
