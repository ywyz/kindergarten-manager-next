"""Transactional desktop weekly-plan service (engineering spec §3-4/§11).

The service owns source authorization, transactions, request receipts,
preview tokens and immutable history.  All structure/derivation/facts work
is delegated to the pure ``weekly_plan_content`` module (B); this module
never lets that helper read another database snapshot.
"""

from __future__ import annotations

import base64
import copy
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ids import new_opaque_id
from app.local import weekly_plan_operations as operations
from app.local import weekly_plan_sources as sources
from app.local import weekly_plan_tokens as tokens
from app.local import weekly_plan_snapshot as confirmation_schema
from app.local.errors import (
    LocalStorageError,
    LocalValidationError,
    LocalWeeklyAckRequired,
    LocalWeeklyConfirmationNotFound,
    LocalWeeklyInvalid,
    LocalWeeklyOperationNotFound,
    LocalWeeklyPlanNotFound,
    LocalWeeklyPreviewStale,
    LocalWeeklySourceChanged,
    LocalWeeklyVersionConflict,
)
from app.local.models import (
    LocalDailyPlanContent,
    LocalSettings,
    LocalTerm,
    LocalWeeklyPlan,
    LocalWeeklyPlanConfirmation,
    LocalWeeklyPlanContent,
)
from app.local.normalize import normalize_request_id
from app.local.profile_service import _term_revision, require_context
from app.local.tx import begin_immediate, read_scope, rollback
from app.services import calendar_service as cal

MAX_CONTENT_BYTES = 1_048_576
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200


def _content_module():
    from app.local import weekly_plan_content

    return weekly_plan_content


def _content_call(function, *args, **kwargs):
    module = _content_module()
    try:
        return function(*args, **kwargs)
    except module.WeeklyContentError as exc:
        raise LocalWeeklyInvalid(
            exc.message,
            details={
                "field_path": getattr(exc, "field_path", ""),
                **getattr(exc, "details", {}),
            },
        ) from None


def _hash(value: Any) -> str:
    return sources.hash_json(value)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _token_expires_at() -> str:
    return (
        datetime.now(timezone.utc)
        + timedelta(seconds=tokens.PREVIEW_TTL_SECONDS)
    ).isoformat()


def _validate_version(value: object, label: str = "expected_draft_version") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise LocalValidationError(f"{label} 必须是正整数")
    return value


def _validate_note(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise LocalWeeklyInvalid("备注必须是字符串或 null")
    if "\x00" in value:
        raise LocalWeeklyInvalid("备注不得包含 NUL")
    return value


def _plan_or_404(session: Session, profile_id: str, plan_id: str) -> LocalWeeklyPlan:
    plan = session.get(LocalWeeklyPlan, plan_id)
    if plan is None or plan.profile_id != profile_id:
        raise LocalWeeklyPlanNotFound()
    return plan


def _current_content(
    session: Session, plan: LocalWeeklyPlan
) -> LocalWeeklyPlanContent:
    content = session.get(
        LocalWeeklyPlanContent, plan.current_draft_id, populate_existing=True
    )
    if (
        content is None
        or content.weekly_plan_id != plan.id
        or content.version != plan.current_draft_version
    ):
        raise LocalStorageError("周计划草稿指针不一致")
    return content


def _draft_payload(content: LocalWeeklyPlanContent) -> dict:
    return {
        "id": content.id,
        "version": content.version,
        "content_hash": content.content_hash,
        "content": content.content_json,
    }


def _summary(plan: LocalWeeklyPlan) -> dict:
    return {
        "id": plan.id,
        "term_id": plan.term_id,
        "week_anchor_date": plan.week_anchor_date.isoformat(),
        "week_number_snapshot": plan.week_number_snapshot,
        "term_start": plan.term_start_date.isoformat(),
        "term_end": plan.term_end_date.isoformat(),
        "header": plan.header_json,
        "current_draft_version": plan.current_draft_version,
        "current_confirmed_version": plan.current_confirmed_version,
    }


def _confirmation_summary(row: LocalWeeklyPlanConfirmation) -> dict:
    summary = {
        "id": row.id,
        "version": row.version,
        "draft_version": row.draft_version,
        "snapshot_hash": row.snapshot_hash,
    }
    snapshot = row.snapshot_json if isinstance(row.snapshot_json, dict) else {}
    if isinstance(snapshot.get("term_name"), str):
        summary["term_name"] = snapshot["term_name"]
    if isinstance(snapshot.get("reissued_from_confirmation_id"), str):
        summary["reissued_from_confirmation_id"] = snapshot[
            "reissued_from_confirmation_id"
        ]
    return summary


def _settings(session: Session) -> LocalSettings:
    settings = session.get(LocalSettings, "singleton")
    if settings is None:
        raise LocalStorageError("本地设置缺失")
    return settings


def _live_snapshot(session: Session, plan: LocalWeeklyPlan) -> dict:
    """Live comparison basis: current term revision/bounds, fixed plan identity.

    The draft's own calendar_basis/header/anchor/week remain the fixed target;
    only the comparison snapshot follows the term's current revision and
    real bounds so a moved term/calendar is visible as stale/warnings.
    """
    settings = _settings(session)
    term = session.get(LocalTerm, plan.term_id)
    if term is None:
        raise LocalStorageError("周计划所属学期缺失")
    revision = _term_revision(session, term)
    return sources.load_source_snapshot(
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
        config_version=settings.config_version,
    )


def _create_snapshot(
    session: Session, *, profile_id: str, term_id: str, anchor: date
) -> tuple[dict, LocalTerm]:
    context = require_context(session, date.today())
    assert context.school_class is not None and context.settings is not None
    term = session.get(LocalTerm, term_id)
    if term is None:
        raise LocalValidationError("学期不存在")
    if anchor.isoweekday() != 1:
        raise LocalValidationError("周起始日期必须是周一")
    if anchor < cal.week_anchor(term.start_date) or anchor > term.end_date:
        raise LocalValidationError("周起始日期不在该学期范围内")
    if anchor + timedelta(days=6) < term.start_date:
        raise LocalValidationError("该周与学期没有交集")
    revision = _term_revision(session, term)
    week_number, _start, _weekday = cal.week_info(term.start_date, anchor)
    header = sources.header_from_class(
        context.settings.school_name, context.school_class
    )
    snapshot = sources.load_source_snapshot(
        session,
        profile_id=profile_id,
        class_id=context.school_class.id,
        term_id=term.id,
        week_anchor_date=anchor,
        calendar_revision_id=revision.id,
        term_start=term.start_date,
        term_end=term.end_date,
        week_number=week_number,
        header=header,
        config_version=context.settings.config_version,
    )
    return snapshot, term


def _find_plan(
    session: Session, *, class_id: str, term_id: str, anchor: date
) -> LocalWeeklyPlan | None:
    return session.scalars(
        select(LocalWeeklyPlan).where(
            LocalWeeklyPlan.class_id == class_id,
            LocalWeeklyPlan.term_id == term_id,
            LocalWeeklyPlan.week_anchor_date == anchor,
        )
    ).first()


def _facts(
    session: Session,
    plan: LocalWeeklyPlan | None,
    content: dict,
    snapshot: dict,
) -> dict:
    facts = _content_call(_content_module().build_facts, content, snapshot)
    if plan is not None and content.get("schema_version") == 2:
        try:
            from app.local import weekly_ai_inputs, weekly_ai_sources

            current = _current_content(session, plan)
            raw = weekly_ai_sources.load_raw_manifest(
                session, plan=plan, content=current
            )
            ai_content = current.content_json
            materials = ai_content.get("materials_provenance")
            materials_version = None
            if isinstance(materials, dict):
                from app.local.models import LocalAIInput

                input_id = materials.get("input_id")
                if isinstance(input_id, str):
                    input_row = session.get(LocalAIInput, input_id)
                    if (
                        input_row is not None
                        and input_row.source_kind == "weekly_plan"
                        and input_row.source_id == plan.id
                        and input_row.weekly_plan_id == plan.id
                        and input_row.profile_id == plan.profile_id
                        and input_row.task_type == "weekly_materials_generate"
                        and type(input_row.input_schema_version) is int
                        and input_row.input_schema_version in (1, 2)
                    ):
                        materials_version = input_row.input_schema_version
            ai_facts = weekly_ai_inputs.build_ai_facts(
                ai_content,
                raw,
                materials_input_schema_version=materials_version,
            )
            for key in ("missing", "stale_sources", "warnings"):
                facts.setdefault(key, [])
                facts[key].extend(list(ai_facts.get(key) or []))
        except Exception:
            # Facts are advisory; a broken optional AI basis must not hide the
            # manual draft or turn a read into a 500.
            pass
    return facts


def _candidates(snapshot: dict) -> list[dict]:
    return _content_call(_content_module().build_source_candidates, snapshot)


def _activity_domains(
    session: Session, plan: LocalWeeklyPlan, snapshot: dict
) -> list[dict]:
    """Per teaching day, the title shown in the week and its domain state.

    A title that already carries a domain needs nothing; an unlabelled one is
    reported with its cached domain (if judged before) or as ``pending``, which
    is what the normal import flow turns into one model judgement.
    """
    from app.local import weekly_activity_domain_service as domain_services
    from app.local import weekly_activity_domain_contracts as domain_contracts

    rows: list[dict] = []
    for day in snapshot["days"]:
        source = day["source"]
        if day["day_state"] != "teaching" or source is None:
            continue
        title = source.get("group_activity_theme")
        domain = domain_contracts.explicit_domain(title)
        if domain is not None or not (title or "").strip():
            continue
        cached = domain_services.cached_domain(
            session,
            profile_id=plan.profile_id,
            daily_plan_id=source["daily_plan_id"],
            content_id=source["content_id"],
            content_version=source["content_version"],
            title=domain_contracts.domain_cache_title(title),
        )
        rows.append(
            {
                "date": day["date"],
                "daily_plan_id": source["daily_plan_id"],
                "content_id": source["content_id"],
                "content_version": source["content_version"],
                "content_hash": source["content_hash"],
                "title": title,
                "domain": cached,
                "status": "cached" if cached else "pending",
            }
        )
    return rows


def _followed_content(content: LocalWeeklyPlanContent, snapshot: dict) -> dict:
    """Read-only daily-follow projection for the current saved week.

    Only the per-date deterministic source/effective values follow the latest
    saved daily plan.  Explicit overrides (including "") stay untouched, and
    game slots/focus/material/calendar identity remain the stored draft so an
    explicit source refresh still owns those choices.

    The projection is never persisted by GET.  Save applies its patch on top of
    this projection, and confirmation preview/confirm build their snapshot from
    it, so screen, saved draft and confirmed Word describe the same daily text.
    """
    module = _content_module()
    refreshed = _content_call(
        module.refresh_content, content.content_json, snapshot
    )["content"]
    followed = copy.deepcopy(content.content_json)
    refreshed_rows = {
        row["date"]: row for row in refreshed["deterministic"]
    }
    rows: list[dict] = []
    for old in followed["deterministic"]:
        live = refreshed_rows.get(old["date"])
        if (
            live is None
            or old["day_state"] != "teaching"
            or live["day_state"] != "teaching"
        ):
            # The stored calendar identity is frozen.  A moved term/calendar
            # must not turn a stored teaching day into a rest day here; that
            # remains the explicit refresh/confirm path.
            rows.append(old)
            continue
        rows.append(
            {
                **old,
                "source_state": live["source_state"],
                "source": copy.deepcopy(live["source"]),
                "effective": copy.deepcopy(live["effective"]),
            }
        )
    followed["deterministic"] = rows
    followed["source_manifest"]["sources"] = [
        {
            "date": row["date"],
            "source_state": row["source_state"],
            "daily_plan_id": row["source"]["daily_plan_id"] if row["source"] else None,
            "content_id": row["source"]["content_id"] if row["source"] else None,
            "content_version": row["source"]["content_version"] if row["source"] else None,
            "content_hash": row["source"]["content_hash"] if row["source"] else None,
        }
        for row in rows
    ]
    _content_call(module.validate_content, followed)
    return followed


def _domain_projection(
    session: Session, plan: LocalWeeklyPlan, followed: dict
) -> dict[str, str]:
    """Per-date display domain for an unlabelled collective-activity title.

    The judged domain is a projection of the daily source, not a teacher
    override and not stored content: the same value is applied to the ordinary
    read, the confirmation snapshot and the Word export, while the source
    identity and its hashes stay untouched. A changed source has its own key.
    """
    from app.local import weekly_activity_domain_contracts as domain_contracts
    from app.local import weekly_activity_domain_service as domain_service

    projection: dict[str, str] = {}
    for row in followed.get("deterministic") or []:
        if row.get("day_state") != "teaching":
            continue
        source = row.get("source")
        if not isinstance(source, dict):
            continue
        title = source.get("group_activity_theme")
        if domain_contracts.explicit_domain(title) is not None:
            continue
        if not (title or "").strip():
            continue
        domain = domain_service.cached_domain(
            session,
            profile_id=plan.profile_id,
            daily_plan_id=source["daily_plan_id"],
            content_id=source["content_id"],
            content_version=source["content_version"],
            title=domain_contracts.domain_cache_title(title),
        )
        if domain:
            projection[row["date"]] = domain
    return projection


def _apply_domain_projection(followed: dict, projection: dict[str, str]) -> dict:
    """Apply the display-domain projection to followed content in place.

    This is the single place the domain becomes visible: only a teaching day
    that follows its daily source and has no teacher override gets the prefix.
    """
    if not projection:
        return followed
    for row in followed.get("deterministic") or []:
        domain = projection.get(row.get("date", ""))
        if not domain or row.get("day_state") != "teaching":
            continue
        override = row.get("override") or {}
        if override.get("group_activity_theme") is not None:
            continue
        effective = row.get("effective") or {}
        text = (effective.get("group_activity_theme") or "").strip()
        if not text:
            continue
        effective["group_activity_theme"] = f"{domain}：{text}"
    return followed

def _new_content(snapshot: dict, *, theme: str = "") -> dict:
    return _content_call(_content_module().new_content, snapshot, theme=theme)


def _manual_ids(patch: dict, previous: dict) -> dict[str, str]:
    """Assign server-owned IDs for new manual slots (client_key only)."""
    mapping: dict[str, str] = {}
    slots = patch.get("outdoor_game_slots")
    if isinstance(slots, dict):
        for value in slots.values():
            if (
                isinstance(value, dict)
                and value.get("source_kind") == "manual"
                and not value.get("manual_item_id")
            ):
                key = value.get("client_key")
                if isinstance(key, str) and key:
                    mapping[key] = new_opaque_id()
    focus = patch.get("focus_area")
    if (
        isinstance(focus, dict)
        and focus.get("source_kind") == "manual"
        and not focus.get("manual_item_id")
    ):
        key = focus.get("client_key")
        if isinstance(key, str) and key:
            mapping[key] = new_opaque_id()
    return mapping


def _explicit_teacher_override_keys(patch: dict) -> set[str]:
    explicit: set[str] = set()
    slots = patch.get("outdoor_game_slots")
    if isinstance(slots, dict):
        for key in operations.OVERRIDE_SLOT_NAMES:
            if key == "focus_area":
                continue
            value = slots.get(key)
            if (
                isinstance(value, dict)
                and value.get("source_kind") == "teacher_override"
            ):
                explicit.add(key)
    focus = patch.get("focus_area")
    if (
        isinstance(focus, dict)
        and focus.get("source_kind") == "teacher_override"
    ):
        explicit.add("focus_area")
    return explicit


def _selector_matches(snapshot: dict, selector: dict, *, section: str) -> bool:
    if selector.get("source_kind") != "daily_plan":
        return False
    if selector.get("section") != section:
        return False
    day = next(
        (
            item
            for item in snapshot["days"]
            if item.get("source")
            and item["source"]["daily_plan_id"] == selector.get("daily_plan_id")
        ),
        None,
    )
    if day is None:
        return False
    source = day["source"]
    if (
        source["content_id"] != selector.get("content_id")
        or source["content_version"] != selector.get("content_version")
        or source["content_hash"] != selector.get("content_hash")
    ):
        return False
    groups = day["morning_groups"] if section == "morning_games" else day["post_group_groups"]
    for group in groups:
        if group["group_id"] != selector.get("group_id"):
            continue
        if any(
            game["game_id"] == selector.get("game_id")
            for game in group["games"]
        ):
            return True
    return False


def _validate_selectors(patch: dict, snapshot: dict) -> None:
    """Reject an explicit *reselect* whose exact source is not in the snapshot.

    A ``teacher_override`` body is not a reselect: it keeps the already-stored
    source identity and only replaces editable text, so it must never be checked
    against the current day snapshot (a changed daily plan is exactly when a
    teacher retypes the words).  Only a genuine ``daily_plan`` selector — i.e. a
    new choice of day content — is subject to the stale-source refusal.
    """
    slots = patch.get("outdoor_game_slots")
    if isinstance(slots, dict):
        for value in slots.values():
            if not isinstance(value, dict):
                continue
            kind = value.get("source_kind")
            if kind in ("manual", "teacher_override"):
                continue
            if kind != "daily_plan" or not _selector_matches(
                snapshot, value, section="morning_games"
            ):
                raise LocalWeeklySourceChanged()
    focus = patch.get("focus_area")
    if isinstance(focus, dict):
        kind = focus.get("source_kind")
        if kind in ("manual", "teacher_override"):
            return
        if kind != "daily_plan" or not _selector_matches(
            snapshot, focus, section="post_group_games"
        ):
            raise LocalWeeklySourceChanged()


def _apply_patch(previous: dict, patch: dict, snapshot: dict) -> dict:
    module = _content_module()
    _validate_selectors(patch, snapshot)
    content = _content_call(
        module.apply_patch,
        previous,
        patch,
        snapshot,
        manual_ids=_manual_ids(patch, previous),
    )
    _content_call(module.validate_content, content, snapshot=snapshot)
    if len(
        _content_call(module.canonical_json, content).encode("utf-8")
    ) > MAX_CONTENT_BYTES:
        raise LocalWeeklyInvalid("周计划正文超过 1MiB 上限")
    return content


def _insert_content(
    session: Session,
    *,
    plan: LocalWeeklyPlan,
    version: int,
    content: dict,
    editor_profile_id: str,
    now: datetime,
    row_id: str | None = None,
) -> LocalWeeklyPlanContent:
    content_hash = _content_call(_content_module().content_hash, content)
    row = LocalWeeklyPlanContent(
        id=row_id or new_opaque_id(),
        weekly_plan_id=plan.id,
        version=version,
        schema_version=_content_call(
            _content_module().content_schema_version, content
        ),
        content_json=content,
        content_hash=content_hash,
        editor_profile_id=editor_profile_id,
        created_at=now,
    )
    session.add(row)
    session.flush()
    plan.current_draft_id = row.id
    plan.current_draft_version = version
    plan.updated_at = now
    session.flush()
    return row


def _write_result(
    plan: LocalWeeklyPlan,
    draft: LocalWeeklyPlanContent | None,
    confirmation: LocalWeeklyPlanConfirmation | None,
    *,
    replayed: bool,
) -> dict:
    return {
        "operation_id": None,
        "request_id": None,
        "status": "committed",
        "weekly_plan_id": plan.id,
        "draft": _draft_payload(draft) if draft is not None else None,
        "confirmation": (
            _confirmation_summary(confirmation)
            if confirmation is not None
            else None
        ),
        "replayed": replayed,
    }


def _receipt_payload(
    result: dict, *, override_proof: str | None = None
) -> dict:
    """Strict flat §11.6 metadata: identifiers only, no body/header/facts.

    V2 adds only the binding ``override_proof`` digest; every other field and
    the v1 bytes/keyset stay unchanged.
    """
    draft = result.get("draft") if isinstance(result.get("draft"), dict) else None
    confirmation = (
        result.get("confirmation")
        if isinstance(result.get("confirmation"), dict)
        else None
    )
    payload = {
        "schema_version": 1,
        "weekly_plan_id": result.get("weekly_plan_id"),
        "draft_id": draft.get("id") if draft else None,
        "draft_version": draft.get("version") if draft else None,
        "confirmation_id": confirmation.get("id") if confirmation else None,
        "confirmation_version": (
            confirmation.get("version") if confirmation else None
        ),
        "snapshot_id": None,
        "token_id": None,
    }
    if override_proof is not None:
        payload["schema_version"] = 2
        payload["override_proof"] = override_proof
    return payload


def _finish_result(session: Session, row, *, replayed: bool) -> dict:
    metadata = dict(row.result_json)
    payload = {
        "operation_id": row.id,
        "request_id": row.request_id,
        "status": "committed",
        "weekly_plan_id": metadata.get("weekly_plan_id"),
        "draft": None,
        "confirmation": None,
        "replayed": replayed,
    }
    draft_id = metadata.get("draft_id")
    if draft_id is not None:
        content = session.get(
            LocalWeeklyPlanContent, draft_id, populate_existing=True
        )
        if (
            content is None
            or content.weekly_plan_id != metadata.get("weekly_plan_id")
            or content.version != metadata.get("draft_version")
        ):
            raise LocalStorageError("周计划回执草稿版本缺失")
        payload["draft"] = _draft_payload(content)
    confirmation_id = metadata.get("confirmation_id")
    if confirmation_id is not None:
        confirmation = session.get(
            LocalWeeklyPlanConfirmation, confirmation_id, populate_existing=True
        )
        if (
            confirmation is None
            or confirmation.weekly_plan_id != metadata.get("weekly_plan_id")
            or confirmation.version != metadata.get("confirmation_version")
        ):
            raise LocalStorageError("周计划回执确认版本缺失")
        payload["confirmation"] = _confirmation_summary(confirmation)
    return payload


def _store(
    session: Session,
    *,
    profile_id: str,
    request_id: str,
    action: str,
    fingerprint: str,
    result: dict,
    override_proof: str | None = None,
    **result_fields: Any,
):
    return operations.store_receipt(
        session,
        profile_id=profile_id,
        request_id=request_id,
        action=action,
        fingerprint=fingerprint,
        result=_receipt_payload(result, override_proof=override_proof),
        **result_fields,
    )


# ---------------------------------------------------------------------------
# Create / read
# ---------------------------------------------------------------------------


def create_preview(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    launch_id: str,
    session_scope_hash: str,
    term_id: object,
    week_anchor_date: object,
) -> dict:
    if not isinstance(term_id, str) or not term_id or len(term_id) > 32:
        raise LocalValidationError("term_id 不合法")
    if not isinstance(week_anchor_date, date):
        raise LocalValidationError("week_anchor_date 必须是日期")
    with read_scope(session):
        context = require_context(session, date.today())
        assert context.school_class is not None
        existing = _find_plan(
            session,
            class_id=context.school_class.id,
            term_id=term_id,
            anchor=week_anchor_date,
        )
        if existing is not None:
            draft = _current_content(session, existing)
            snapshot = _live_snapshot(session, existing)
            confirmed = None
            if existing.current_confirmed_id:
                row = session.get(
                    LocalWeeklyPlanConfirmation,
                    existing.current_confirmed_id,
                )
                if row is not None and row.weekly_plan_id == existing.id:
                    confirmed = _confirmation_summary(row)
            return {
                "status": "existing",
                "plan": _summary(existing),
                "draft": _draft_payload(draft),
                "confirmed": confirmed,
                "source_candidates": _candidates(snapshot),
                "source_context_hash": snapshot["source_context_hash"],
                "facts": _facts(session, existing, draft.content_json, snapshot),
                "create_token": None,
                "expected_config_version": None,
                "expires_at": None,
            }
        snapshot, term = _create_snapshot(
            session,
            profile_id=profile_id,
            term_id=term_id,
            anchor=week_anchor_date,
        )
    content = _new_content(snapshot)
    object_id = f"{term_id}:{week_anchor_date.isoformat()}"
    create_token = tokens.issue_token(
        runtime,
        purpose="create",
        profile_id=profile_id,
        launch_id=launch_id,
        session_scope_hash=session_scope_hash,
        object_id=object_id,
        expected_version=snapshot["config_version"],
        source_context_hash=snapshot["source_context_hash"],
        target_hash=_hash(snapshot["header"]),
    )
    return {
        "status": "new",
        "header": snapshot["header"],
        "week_number": snapshot["week_number"],
        "calendar": {
            "week_anchor_date": snapshot["week_anchor_date"],
            "term_start": snapshot["term_start"],
            "term_end": snapshot["term_end"],
            "calendar_revision_id": snapshot["calendar_revision_id"],
            "days": [
                {
                    "date": item["date"],
                    "day_state": item["day_state"],
                    "source_state": item["source_state"],
                }
                for item in snapshot["days"]
            ],
        },
        "source_candidates": _candidates(snapshot),
        "source_context_hash": snapshot["source_context_hash"],
        "facts": _facts(session, None, content, snapshot),
        "create_token": create_token,
        "expected_config_version": snapshot["config_version"],
        "expires_at": _token_expires_at(),
    }


def create_or_open(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    launch_id: str,
    session_scope_hash: str,
    request_id: object,
    term_id: object,
    week_anchor_date: object,
    expected_config_version: object,
    context_token: object,
) -> tuple[dict, bool]:
    rid = normalize_request_id(request_id)
    if not isinstance(term_id, str) or not term_id:
        raise LocalValidationError("term_id 不合法")
    if not isinstance(week_anchor_date, date):
        raise LocalValidationError("week_anchor_date 必须是日期")
    expected = _validate_version(expected_config_version, "expected_config_version")
    payload = {
        "term_id": term_id,
        "week_anchor_date": week_anchor_date.isoformat(),
        "expected_config_version": expected,
        "context_token_hash": tokens.token_hash(str(context_token)),
    }
    fingerprint = operations.fingerprint("create", payload)
    with read_scope(session):
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="create",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            return _finish_result(session, receipt, replayed=True), False
        context = require_context(session, date.today())
        assert context.school_class is not None
        existing = _find_plan(
            session,
            class_id=context.school_class.id,
            term_id=term_id,
            anchor=week_anchor_date,
        )
    if existing is not None:
        begin_immediate(session)
        try:
            receipt = operations.find_receipt(
                session,
                profile_id=profile_id,
                request_id=rid,
                action="create",
                fingerprint=fingerprint,
            )
            if receipt is not None:
                response = _finish_result(session, receipt, replayed=True)
                rollback(session)
                return response, False
            context = require_context(session, date.today())
            assert context.school_class is not None
            existing = _find_plan(
                session,
                class_id=context.school_class.id,
                term_id=term_id,
                anchor=week_anchor_date,
            )
            if existing is not None:
                draft = _current_content(session, existing)
                result = _write_result(existing, draft, None, replayed=False)
                receipt = _store(
                    session,
                    profile_id=profile_id,
                    request_id=rid,
                    action="create",
                    fingerprint=fingerprint,
                    result=result,
                    weekly_plan_id=existing.id,
                    result_draft_id=draft.id,
                    result_draft_version=draft.version,
                )
                response = _finish_result(session, receipt, replayed=False)
                session.commit()
                return response, False
            rollback(session)
        except BaseException:
            rollback(session)
            raise
    tokens.verify_token(
        runtime,
        context_token,
        purpose="create",
        profile_id=profile_id,
        launch_id=launch_id,
        session_scope_hash=session_scope_hash,
        object_id=f"{term_id}:{week_anchor_date.isoformat()}",
        expected_version=expected,
    )
    begin_immediate(session)
    try:
        context = require_context(session, date.today())
        assert context.school_class is not None and context.settings is not None
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="create",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            result = _finish_result(session, receipt, replayed=True)
            rollback(session)
            return result, False
        existing = _find_plan(
            session,
            class_id=context.school_class.id,
            term_id=term_id,
            anchor=week_anchor_date,
        )
        if existing is not None:
            draft = _current_content(session, existing)
            result = _write_result(existing, draft, None, replayed=False)
            receipt = _store(
                session,
                profile_id=profile_id,
                request_id=rid,
                action="create",
                fingerprint=fingerprint,
                result=result,
                weekly_plan_id=existing.id,
                result_draft_id=draft.id,
                result_draft_version=draft.version,
            )
            response = _finish_result(session, receipt, replayed=False)
            session.commit()
            return response, False
        if context.settings.config_version != expected:
            raise LocalWeeklyVersionConflict(
                details={"config_version": context.settings.config_version}
            )
        snapshot, term = _create_snapshot(
            session,
            profile_id=profile_id,
            term_id=term_id,
            anchor=week_anchor_date,
        )
        if snapshot["config_version"] != expected:
            raise LocalWeeklyVersionConflict(
                details={"config_version": snapshot["config_version"]}
            )
        tokens.verify_token(
            runtime,
            context_token,
            purpose="create",
            profile_id=profile_id,
            launch_id=launch_id,
            session_scope_hash=session_scope_hash,
            object_id=f"{term_id}:{week_anchor_date.isoformat()}",
            expected_version=expected,
            source_context_hash=snapshot["source_context_hash"],
        )
        content = _new_content(snapshot)
        now = _utc_now()
        plan = LocalWeeklyPlan(
            id=new_opaque_id(),
            profile_id=profile_id,
            class_id=snapshot["class_id"],
            term_id=term.id,
            week_anchor_date=week_anchor_date,
            week_number_snapshot=snapshot["week_number"],
            term_start_date=date.fromisoformat(snapshot["term_start"]),
            term_end_date=date.fromisoformat(snapshot["term_end"]),
            calendar_revision_id=snapshot["calendar_revision_id"],
            header_json=snapshot["header"],
            header_hash=_hash(snapshot["header"]),
            current_draft_id="pending",
            current_draft_version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(plan)
        session.flush()
        row = _insert_content(
            session,
            plan=plan,
            version=1,
            content=content,
            editor_profile_id=profile_id,
            now=now,
        )
        result = _write_result(plan, row, None, replayed=False)
        receipt = _store(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="create",
            fingerprint=fingerprint,
            result=result,
            weekly_plan_id=plan.id,
            result_draft_id=row.id,
            result_draft_version=row.version,
        )
        response = _finish_result(session, receipt, replayed=False)
        session.commit()
        return response, True
    except BaseException:
        rollback(session)
        raise


def list_plans(
    session: Session,
    *,
    profile_id: str,
    term_id: str | None = None,
    week_number: int | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise LocalValidationError("limit 不合法")
    limit = max(1, min(limit, MAX_LIST_LIMIT))
    if week_number is not None and (
        isinstance(week_number, bool)
        or not isinstance(week_number, int)
        or week_number < 1
    ):
        raise LocalValidationError("week_number 不合法")
    if week_number is not None and not term_id:
        raise LocalValidationError("按周筛选必须指定学期")
    with read_scope(session):
        context = require_context(session, date.today())
        assert context.school_class is not None
        query = select(LocalWeeklyPlan).where(
            LocalWeeklyPlan.profile_id == profile_id,
            LocalWeeklyPlan.class_id == context.school_class.id,
        )
        if term_id is not None:
            query = query.where(LocalWeeklyPlan.term_id == term_id)
        term_week_numbers: list[int] | None = None
        if term_id is not None:
            # A separate complete aggregate, independent of the current
            # page/cursor and week/date filters.  The UI unions this with
            # the current term calendar so a frozen week that falls outside
            # a later shortened range remains selectable.
            term_week_numbers = sorted(
                session.scalars(
                    select(LocalWeeklyPlan.week_number_snapshot)
                    .where(
                        LocalWeeklyPlan.profile_id == profile_id,
                        LocalWeeklyPlan.class_id == context.school_class.id,
                        LocalWeeklyPlan.term_id == term_id,
                    )
                    .distinct()
                ).all()
            )
        if week_number is not None:
            # Filter the frozen display identity, not a fresh calculation
            # from the current term boundary.  Existing plans keep the
            # week number shown in the list even after a term range change.
            query = query.where(
                LocalWeeklyPlan.week_number_snapshot == week_number
            )
        if from_date is not None:
            query = query.where(LocalWeeklyPlan.week_anchor_date >= from_date)
        if to_date is not None:
            query = query.where(LocalWeeklyPlan.week_anchor_date <= to_date)
        if cursor:
            try:
                raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
                anchor_raw, plan_id = raw.decode("utf-8").split("\x00", 1)
                anchor = date.fromisoformat(anchor_raw)
            except (ValueError, UnicodeDecodeError):
                raise LocalValidationError("cursor 不合法") from None
            query = query.where(
                (LocalWeeklyPlan.week_anchor_date < anchor)
                | (
                    (LocalWeeklyPlan.week_anchor_date == anchor)
                    & (LocalWeeklyPlan.id < plan_id)
                )
            )
        rows = session.scalars(
            query.order_by(
                LocalWeeklyPlan.week_anchor_date.desc(),
                LocalWeeklyPlan.id.desc(),
            ).limit(limit + 1)
        ).all()
        has_more = len(rows) > limit
        rows = rows[:limit]
        items = []
        for plan in rows:
            content = _current_content(session, plan)
            snapshot = _live_snapshot(session, plan)
            item = _summary(plan)
            item["facts"] = _facts(
                session, plan, _followed_content(content, snapshot), snapshot
            )
            items.append(item)
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = base64.urlsafe_b64encode(
                f"{last.week_anchor_date.isoformat()}\x00{last.id}".encode("utf-8")
            ).rstrip(b"=").decode("ascii")
        result: dict[str, Any] = {
            "items": items,
            "next_cursor": next_cursor,
        }
        if term_week_numbers is not None:
            result["term_week_numbers"] = term_week_numbers
        return result


def get_detail(session: Session, *, profile_id: str, plan_id: str) -> dict:
    with read_scope(session):
        plan = _plan_or_404(session, profile_id, plan_id)
        content = _current_content(session, plan)
        snapshot = _live_snapshot(session, plan)
        unprojected = _followed_content(content, snapshot)
        followed = _apply_domain_projection(
            copy.deepcopy(unprojected),
            _domain_projection(session, plan, unprojected),
        )
        confirmation = None
        if plan.current_confirmed_id:
            row = session.get(
                LocalWeeklyPlanConfirmation, plan.current_confirmed_id
            )
            if row is not None and row.weekly_plan_id == plan.id:
                confirmation = _confirmation_summary(row)
        followed_hash = _content_call(_content_module().content_hash, followed)
        return {
            "plan": _summary(plan),
            "draft": _draft_payload(content),
            "daily_follow": {
                "deterministic": followed["deterministic"],
                "source_manifest_sources": followed["source_manifest"]["sources"],
                "content_hash": followed_hash,
                "changed": followed_hash != content.content_hash,
            },
            "confirmed": confirmation,
            "source_candidates": _candidates(snapshot),
            "source_context_hash": snapshot["source_context_hash"],
            "facts": _facts(session, plan, unprojected, snapshot),
            "activity_domains": _activity_domains(session, plan, snapshot),
        }


def activity_context(
    session: Session, *, profile_id: str, plan_id: str, date_text: object
) -> dict:
    """Read-only saved activity basis for one teaching day's morning talk."""
    if not isinstance(date_text, str) or not date_text:
        raise LocalValidationError("date 不合法")
    try:
        date.fromisoformat(date_text)
    except ValueError:
        raise LocalValidationError("date 不合法") from None
    from app.local import weekly_ai_sources

    with read_scope(session):
        plan = _plan_or_404(session, profile_id, plan_id)
        content = _current_content(session, plan)
        return weekly_ai_sources.load_activity_context(
            session, plan=plan, content=content, date_text=date_text
        )


# ---------------------------------------------------------------------------
# Save
# ---------------------------------------------------------------------------


def save_draft(
    session: Session,
    *,
    profile_id: str,
    request_id: object,
    plan_id: str,
    expected_draft_version: object,
    patch: object,
) -> dict:
    rid = normalize_request_id(request_id)
    expected = _validate_version(expected_draft_version)
    if not isinstance(patch, dict):
        raise LocalWeeklyInvalid("patch 必须是对象")
    fingerprint = operations.fingerprint(
        "save",
        {
            "plan_id": plan_id,
            "expected_draft_version": expected,
            "patch": patch,
        },
    )
    with read_scope(session):
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="save",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            return _finish_result(session, receipt, replayed=True)
    begin_immediate(session)
    try:
        plan = _plan_or_404(session, profile_id, plan_id)
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="save",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            result = _finish_result(session, receipt, replayed=True)
            rollback(session)
            return result
        content = _current_content(session, plan)
        if content.version != expected:
            raise LocalWeeklyVersionConflict(
                details={"draft_version": content.version}
            )
        snapshot = _live_snapshot(session, plan)
        new_content = _apply_patch(
            _followed_content(content, snapshot), patch, snapshot
        )
        new_hash = _content_call(
            _content_module().content_hash, new_content
        )
        now = _utc_now()
        proof = None
        if new_hash == content.content_hash:
            row = content
        else:
            row = _insert_content(
                session,
                plan=plan,
                version=content.version + 1,
                content=new_content,
                editor_profile_id=profile_id,
                now=now,
            )
            explicit = _explicit_teacher_override_keys(patch)
            if explicit:
                changed = operations.changed_daily_overrides(
                    content.content_json, new_content
                )
                if explicit.intersection(changed):
                    proof = operations.override_proof(
                        profile_id=profile_id,
                        plan_id=plan.id,
                        request_id=rid,
                        input_fingerprint=fingerprint,
                        draft_id=row.id,
                        draft_version=row.version,
                        previous_hash=content.content_hash,
                        draft_hash=new_hash,
                        keys=sorted(changed),
                    )
        result = _write_result(plan, row, None, replayed=False)
        receipt = _store(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="save",
            fingerprint=fingerprint,
            result=result,
            override_proof=proof,
            weekly_plan_id=plan.id,
            result_draft_id=row.id,
            result_draft_version=row.version,
        )
        response = _finish_result(session, receipt, replayed=False)
        session.commit()
        return response
    except BaseException:
        rollback(session)
        raise


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------


def refresh_preview(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    launch_id: str,
    session_scope_hash: str,
    plan_id: str,
    expected_draft_version: object,
) -> dict:
    expected = _validate_version(expected_draft_version)
    with read_scope(session):
        plan = _plan_or_404(session, profile_id, plan_id)
        content = _current_content(session, plan)
        if content.version != expected:
            raise LocalWeeklyVersionConflict(
                details={"draft_version": content.version}
            )
        snapshot = _live_snapshot(session, plan)
    refreshed = _content_call(
        _content_module().refresh_content, content.content_json, snapshot
    )
    target = refreshed["content"]
    target_hash = _content_call(_content_module().content_hash, target)
    token = tokens.issue_token(
        runtime,
        purpose="refresh",
        profile_id=profile_id,
        launch_id=launch_id,
        session_scope_hash=session_scope_hash,
        object_id=plan.id,
        expected_version=expected,
        source_context_hash=snapshot["source_context_hash"],
        target_hash=target_hash,
    )
    return {
        "target_draft_version": expected + 1,
        "content": target,
        "content_hash": target_hash,
        "differences": refreshed.get("differences", []),
        "preserved": refreshed.get("preserved", []),
        "source_candidates": _candidates(snapshot),
        "source_context_hash": snapshot["source_context_hash"],
        "facts": _facts(session, plan, target, snapshot),
        "preview_token": token,
        "expires_at": _token_expires_at(),
    }


def refresh_sources(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    launch_id: str,
    session_scope_hash: str,
    request_id: object,
    plan_id: str,
    expected_draft_version: object,
    preview_token: object,
) -> dict:
    rid = normalize_request_id(request_id)
    expected = _validate_version(expected_draft_version)
    fingerprint = operations.fingerprint(
        "refresh",
        {
            "plan_id": plan_id,
            "expected_draft_version": expected,
            "preview_token_hash": tokens.token_hash(str(preview_token)),
        },
    )
    with read_scope(session):
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="refresh",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            return _finish_result(session, receipt, replayed=True)
    begin_immediate(session)
    try:
        plan = _plan_or_404(session, profile_id, plan_id)
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="refresh",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            result = _finish_result(session, receipt, replayed=True)
            rollback(session)
            return result
        content = _current_content(session, plan)
        if content.version != expected:
            raise LocalWeeklyVersionConflict(
                details={"draft_version": content.version}
            )
        snapshot = _live_snapshot(session, plan)
        payload = tokens.verify_token(
            runtime,
            preview_token,
            purpose="refresh",
            profile_id=profile_id,
            launch_id=launch_id,
            session_scope_hash=session_scope_hash,
            object_id=plan.id,
            expected_version=expected,
            source_context_hash=snapshot["source_context_hash"],
        )
        refreshed = _content_call(
            _content_module().refresh_content, content.content_json, snapshot
        )
        target = refreshed["content"]
        target_hash = _content_call(_content_module().content_hash, target)
        if payload.get("target_hash") != target_hash:
            raise LocalWeeklyPreviewStale()
        row = _insert_content(
            session,
            plan=plan,
            version=content.version + 1,
            content=target,
            editor_profile_id=profile_id,
            now=_utc_now(),
        )
        result = _write_result(plan, row, None, replayed=False)
        receipt = _store(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="refresh",
            fingerprint=fingerprint,
            result=result,
            weekly_plan_id=plan.id,
            result_draft_id=row.id,
            result_draft_version=row.version,
        )
        response = _finish_result(session, receipt, replayed=False)
        session.commit()
        return response
    except BaseException:
        rollback(session)
        raise


# ---------------------------------------------------------------------------
# Confirmation / history
# ---------------------------------------------------------------------------


def _current_term_name(session: Session, plan: LocalWeeklyPlan) -> str:
    term = session.get(LocalTerm, plan.term_id)
    if term is None:
        raise LocalStorageError("周计划所属学期缺失")
    return term.name


def _load_reissue_source(
    session: Session,
    *,
    plan: LocalWeeklyPlan,
    source_confirmation_id: str,
) -> tuple[LocalWeeklyPlanConfirmation, dict]:
    if (
        not isinstance(source_confirmation_id, str)
        or not (1 <= len(source_confirmation_id) <= 32)
    ):
        raise LocalWeeklyConfirmationNotFound()
    row = session.get(LocalWeeklyPlanConfirmation, source_confirmation_id)
    if row is None or row.weekly_plan_id != plan.id:
        raise LocalWeeklyConfirmationNotFound()
    try:
        snapshot = confirmation_schema.validate_confirmation_snapshot(
            row.snapshot_json
        )
    except LocalWeeklyInvalid as exc:
        raise LocalWeeklyConfirmationNotFound() from exc
    if (
        row.draft_id != snapshot["draft_id"]
        or row.draft_version != snapshot["draft_version"]
        or row.snapshot_hash != confirmation_schema.snapshot_hash(snapshot)
        or confirmation_schema.canonical_json(row.facts_json)
        != confirmation_schema.canonical_json(snapshot["facts"])
        or _hash(row.facts_json) != row.facts_hash
        or snapshot["weekly_plan_id"] != plan.id
        or snapshot["profile_id"] != plan.profile_id
        or snapshot["class_id"] != plan.class_id
        or snapshot["term_id"] != plan.term_id
    ):
        raise LocalWeeklyConfirmationNotFound()
    return row, snapshot


def _reissue_snapshot(
    source_snapshot: dict,
    *,
    source_confirmation_id: str,
    term_name: str,
) -> tuple[dict, str]:
    target = copy.deepcopy(source_snapshot)
    target["term_name"] = term_name
    target["reissued_from_confirmation_id"] = source_confirmation_id
    target = confirmation_schema.validate_confirmation_snapshot(target)
    return target, confirmation_schema.snapshot_hash(target)


def _reissue_target(
    session: Session,
    *,
    plan: LocalWeeklyPlan,
    source_confirmation_id: str,
) -> tuple[dict, str, str]:
    row, snapshot = _load_reissue_source(
        session,
        plan=plan,
        source_confirmation_id=source_confirmation_id,
    )
    term_name = _current_term_name(session, plan)
    if snapshot.get("term_name") == term_name:
        raise LocalWeeklyInvalid(
            "当前学期名称与该确认版本相同，无需另存新确认"
        )
    target, target_hash = _reissue_snapshot(
        snapshot,
        source_confirmation_id=row.id,
        term_name=term_name,
    )
    source_hash = _hash(snapshot)
    return target, target_hash, source_hash


def confirmation_preview(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    launch_id: str,
    session_scope_hash: str,
    plan_id: str,
    expected_draft_version: object,
    source_confirmation_id: str | None = None,
) -> dict:
    expected = _validate_version(expected_draft_version)
    with read_scope(session):
        plan = _plan_or_404(session, profile_id, plan_id)
        content = _current_content(session, plan)
        if content.version != expected:
            raise LocalWeeklyVersionConflict(
                details={"draft_version": content.version}
            )
        term_name = _current_term_name(session, plan)
        if source_confirmation_id is not None:
            target, target_hash, source_hash = _reissue_target(
                session,
                plan=plan,
                source_confirmation_id=source_confirmation_id,
            )
            facts_hash = _hash(target["facts"])
            source_context_hash = source_hash
            projected_id = target["draft_id"]
            projected_version = target["draft_version"]
        else:
            live = _live_snapshot(session, plan)
            followed = _followed_content(content, live)
            followed_hash = _content_call(
                _content_module().content_hash, followed
            )
            projected_id = content.id
            projected_version = content.version
            if followed_hash != content.content_hash:
                # The confirmation will materialize this exact projection as a
                # new immutable draft before writing the confirmation.
                projected_id = new_opaque_id()
                projected_version = content.version + 1
            facts = _facts(session, plan, followed, live)
            target = _confirmation_snapshot(
                plan,
                content,
                facts,
                term_name=term_name,
                followed=followed,
                draft_id=projected_id,
                draft_version=projected_version,
                domains=_domain_projection(session, plan, followed),
            )
            target_hash = confirmation_schema.snapshot_hash(target)
            facts_hash = _hash(facts)
            source_context_hash = live["source_context_hash"]
    token = tokens.issue_token(
        runtime,
        purpose="confirm",
        profile_id=profile_id,
        launch_id=launch_id,
        session_scope_hash=session_scope_hash,
        object_id=plan.id,
        expected_version=expected,
        source_context_hash=source_context_hash,
        facts_hash=facts_hash,
        target_hash=target_hash,
        draft_id=projected_id,
        draft_version=projected_version,
    )
    return {
        "target": target,
        "target_hash": target_hash,
        "preview_token": token,
        "expires_at": _token_expires_at(),
    }


def _confirmation_snapshot(
    plan: LocalWeeklyPlan,
    content: LocalWeeklyPlanContent,
    facts: dict,
    *,
    term_name: str | None = None,
    followed: dict | None = None,
    draft_id: str | None = None,
    draft_version: int | None = None,
    domains: dict[str, str] | None = None,
) -> dict:
    body = content.content_json if followed is None else followed
    content_hash = (
        content.content_hash
        if followed is None
        else _content_call(_content_module().content_hash, body)
    )
    snapshot = confirmation_schema.build_confirmation_snapshot(
        weekly_plan_id=plan.id,
        profile_id=plan.profile_id,
        class_id=plan.class_id,
        term_id=plan.term_id,
        draft_id=draft_id or content.id,
        draft_version=draft_version or content.version,
        content_hash=content_hash,
        header=plan.header_json,
        creation_context={
            "week_anchor_date": plan.week_anchor_date.isoformat(),
            "week_number_snapshot": plan.week_number_snapshot,
            "term_start": plan.term_start_date.isoformat(),
            "term_end": plan.term_end_date.isoformat(),
            "calendar_revision_id": plan.calendar_revision_id,
        },
        content=body,
        facts=facts,
        term_name=term_name,
    )
    if domains:
        # Freeze the judged display domain into the immutable snapshot at
        # confirmation time: the historical Word must not follow a later cache
        # change, and the stored draft still keeps no override.
        columns = [dict(column) for column in snapshot["columns"]]
        for column in columns:
            domain = domains.get(column.get("date", ""))
            if domain and column.get("day_state") == "teaching":
                column["group_activity_domain"] = domain
        snapshot["columns"] = columns
        snapshot = confirmation_schema.validate_confirmation_snapshot(snapshot)
    return snapshot


def confirm(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    launch_id: str,
    session_scope_hash: str,
    request_id: object,
    plan_id: str,
    expected_draft_version: object,
    context_token: object,
    ack_missing: object,
    ack_stale: object,
    note: object = None,
    source_confirmation_id: str | None = None,
) -> dict:
    rid = normalize_request_id(request_id)
    expected = _validate_version(expected_draft_version)
    if not isinstance(ack_missing, bool) or not isinstance(ack_stale, bool):
        raise LocalValidationError("ack_missing/ack_stale 必须是布尔值")
    note_value = _validate_note(note)
    fingerprint_payload = {
        "plan_id": plan_id,
        "expected_draft_version": expected,
        "context_token_hash": tokens.token_hash(str(context_token)),
        "ack_missing": ack_missing,
        "ack_stale": ack_stale,
        "note": note_value,
    }
    if source_confirmation_id is not None:
        fingerprint_payload["source_confirmation_id"] = source_confirmation_id
    fingerprint = operations.fingerprint("confirm", fingerprint_payload)
    with read_scope(session):
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="confirm",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            return _finish_result(session, receipt, replayed=True)
    begin_immediate(session)
    try:
        plan = _plan_or_404(session, profile_id, plan_id)
        receipt = operations.find_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="confirm",
            fingerprint=fingerprint,
        )
        if receipt is not None:
            result = _finish_result(session, receipt, replayed=True)
            rollback(session)
            return result
        content = _current_content(session, plan)
        if content.version != expected:
            raise LocalWeeklyVersionConflict(
                details={"draft_version": content.version}
            )
        term_name = _current_term_name(session, plan)
        if source_confirmation_id is not None:
            snapshot_json, snapshot_hash, source_hash = _reissue_target(
                session,
                plan=plan,
                source_confirmation_id=source_confirmation_id,
            )
            facts = copy.deepcopy(snapshot_json["facts"])
            facts_hash = _hash(facts)
            source_context_hash = source_hash
            confirmation_draft_id = snapshot_json["draft_id"]
            confirmation_draft_version = snapshot_json["draft_version"]
        else:
            live = _live_snapshot(session, plan)
            followed = _followed_content(content, live)
            followed_hash = _content_call(
                _content_module().content_hash, followed
            )
            facts = _facts(session, plan, followed, live)
            facts_hash = _hash(facts)
            source_context_hash = live["source_context_hash"]

            payload = tokens.verify_token(
                runtime,
                context_token,
                purpose="confirm",
                profile_id=profile_id,
                launch_id=launch_id,
                session_scope_hash=session_scope_hash,
                object_id=plan.id,
                expected_version=expected,
                source_context_hash=source_context_hash,
                facts_hash=facts_hash,
            )
            token_draft_id = payload.get("draft_id")
            token_draft_version = payload.get("draft_version")
            if (
                not isinstance(token_draft_id, str)
                or not token_draft_id
                or isinstance(token_draft_version, bool)
                or not isinstance(token_draft_version, int)
            ):
                raise LocalWeeklyPreviewStale()
            if followed_hash != content.content_hash:
                if token_draft_version != content.version + 1:
                    raise LocalWeeklyPreviewStale()
                snapshot_json = _confirmation_snapshot(
                    plan,
                    content,
                    facts,
                    term_name=term_name,
                    followed=followed,
                    draft_id=token_draft_id,
                    draft_version=token_draft_version,
                    domains=_domain_projection(session, plan, followed),
                )
                snapshot_hash = confirmation_schema.snapshot_hash(
                    snapshot_json
                )
                if payload.get("target_hash") != snapshot_hash:
                    raise LocalWeeklyPreviewStale()
                if facts.get("missing") and not ack_missing:
                    raise LocalWeeklyAckRequired(details={"reason": "missing"})
                if facts.get("stale_sources") and not ack_stale:
                    raise LocalWeeklyAckRequired(details={"reason": "stale"})
                # Only after the preview token and acknowledgements are
                # verified may the source-follow projection become a new
                # immutable draft row.  Confirmation then binds that row's
                # actual id/version/hash, which the export loader re-checks.
                content = _insert_content(
                    session,
                    plan=plan,
                    version=token_draft_version,
                    content=followed,
                    editor_profile_id=profile_id,
                    now=_utc_now(),
                    row_id=token_draft_id,
                )
                materialized = _confirmation_snapshot(
                    plan,
                    content,
                    facts,
                    term_name=term_name,
                    domains=_domain_projection(session, plan, followed),
                )
                if (
                    confirmation_schema.snapshot_hash(materialized)
                    != snapshot_hash
                ):
                    raise LocalWeeklyPreviewStale()
                snapshot_json = materialized
                confirmation_draft_id = content.id
                confirmation_draft_version = content.version
            else:
                if (
                    token_draft_id != content.id
                    or token_draft_version != content.version
                ):
                    raise LocalWeeklyPreviewStale()
                snapshot_json = _confirmation_snapshot(
                    plan,
                    content,
                    facts,
                    term_name=term_name,
                    domains=_domain_projection(
                        session, plan, _followed_content(content, live)
                    ),
                )
                snapshot_hash = confirmation_schema.snapshot_hash(
                    snapshot_json
                )
                if payload.get("target_hash") != snapshot_hash:
                    raise LocalWeeklyPreviewStale()
                confirmation_draft_id = content.id
                confirmation_draft_version = content.version
        if source_confirmation_id is not None:
            tokens.verify_token(
                runtime,
                context_token,
                purpose="confirm",
                profile_id=profile_id,
                launch_id=launch_id,
                session_scope_hash=session_scope_hash,
                object_id=plan.id,
                expected_version=expected,
                source_context_hash=source_context_hash,
                facts_hash=facts_hash,
                target_hash=snapshot_hash,
            )
            if facts.get("missing") and not ack_missing:
                raise LocalWeeklyAckRequired(details={"reason": "missing"})
            if facts.get("stale_sources") and not ack_stale:
                raise LocalWeeklyAckRequired(details={"reason": "stale"})
        if source_confirmation_id is not None:
            duplicate = next(
                (
                    candidate
                    for candidate in session.scalars(
                        select(LocalWeeklyPlanConfirmation)
                        .where(
                            LocalWeeklyPlanConfirmation.weekly_plan_id == plan.id
                        )
                        .order_by(
                            LocalWeeklyPlanConfirmation.version.desc()
                        )
                    ).all()
                    if confirmation_schema.canonical_json(
                        candidate.snapshot_json
                    )
                    == confirmation_schema.canonical_json(snapshot_json)
                ),
                None,
            )
            if duplicate is not None:
                result = _write_result(
                    plan, content, duplicate, replayed=True
                )
                receipt = _store(
                    session,
                    profile_id=profile_id,
                    request_id=rid,
                    action="confirm",
                    fingerprint=fingerprint,
                    result=result,
                    weekly_plan_id=plan.id,
                    result_draft_id=content.id,
                    result_draft_version=content.version,
                    result_confirmed_id=duplicate.id,
                    result_confirmed_version=duplicate.version,
                )
                response = _finish_result(
                    session, receipt, replayed=True
                )
                session.commit()
                return response
        version = (
            session.scalar(
                select(func.max(LocalWeeklyPlanConfirmation.version)).where(
                    LocalWeeklyPlanConfirmation.weekly_plan_id == plan.id
                )
            )
            or 0
        ) + 1
        now = _utc_now()
        row = LocalWeeklyPlanConfirmation(
            id=new_opaque_id(),
            weekly_plan_id=plan.id,
            version=version,
            draft_id=confirmation_draft_id,
            draft_version=confirmation_draft_version,
            schema_version=1,
            snapshot_json=snapshot_json,
            snapshot_hash=snapshot_hash,
            facts_json=facts,
            facts_hash=facts_hash,
            note=note_value,
            confirmed_by=profile_id,
            confirmed_at=now,
        )
        session.add(row)
        session.flush()
        plan.current_confirmed_id = row.id
        plan.current_confirmed_version = row.version
        plan.updated_at = now
        session.flush()
        result = _write_result(plan, content, row, replayed=False)
        receipt = _store(
            session,
            profile_id=profile_id,
            request_id=rid,
            action="confirm",
            fingerprint=fingerprint,
            result=result,
            weekly_plan_id=plan.id,
            result_draft_id=content.id,
            result_draft_version=content.version,
            result_confirmed_id=row.id,
            result_confirmed_version=row.version,
        )
        response = _finish_result(session, receipt, replayed=False)
        session.commit()
        return response
    except BaseException:
        rollback(session)
        raise


def list_confirmations(
    session: Session, *, profile_id: str, plan_id: str
) -> dict:
    with read_scope(session):
        plan = _plan_or_404(session, profile_id, plan_id)
        rows = session.scalars(
            select(LocalWeeklyPlanConfirmation)
            .where(LocalWeeklyPlanConfirmation.weekly_plan_id == plan.id)
            .order_by(LocalWeeklyPlanConfirmation.version.desc())
        ).all()
        return {"items": [_confirmation_summary(row) for row in rows]}


def get_confirmation(
    session: Session, *, profile_id: str, plan_id: str, confirmation_id: str
) -> dict:
    with read_scope(session):
        plan = _plan_or_404(session, profile_id, plan_id)
        row = session.get(LocalWeeklyPlanConfirmation, confirmation_id)
        if row is None or row.weekly_plan_id != plan.id:
            raise LocalWeeklyConfirmationNotFound()
        return {
            "confirmation": _confirmation_summary(row),
            "snapshot": row.snapshot_json,
            "note": row.note,
            "confirmed_by": row.confirmed_by,
            "confirmed_at": row.confirmed_at.isoformat(),
        }


def get_operation(
    session: Session, *, profile_id: str, request_id: str
) -> dict:
    with read_scope(session):
        row = operations.find_receipt(
            session, profile_id=profile_id, request_id=request_id
        )
        if row is None:
            raise LocalWeeklyOperationNotFound()
        return dict(row.result_json)


def resolve_activity_domain(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    plan_id: str,
    date_text: object,
    request_id: object,
) -> dict:
    plan = _plan_or_404(session, profile_id, plan_id)
    if not isinstance(date_text, str) or not date_text:
        raise LocalValidationError("date 不合法")
    with read_scope(session):
        snapshot = _live_snapshot(session, plan)
        day = next(
            (item for item in snapshot["days"] if item["date"] == date_text),
            None,
        )
        if day is None or day["source"] is None:
            raise LocalValidationError("该日期没有本人日计划来源")
        source = day["source"]
        title = source.get("group_activity_theme")
        from app.local import weekly_activity_domain_contracts as domain_contracts
        from app.local import weekly_activity_domain_service as domain_service

        if domain_contracts.explicit_domain(title) is not None:
            raise LocalValidationError("该题名已有领域，无需判断")
        if not (title or "").strip():
            raise LocalValidationError("该集体活动没有题名")
        grade = snapshot["header"]["grade"]
        content = session.get(
            LocalDailyPlanContent, source["content_id"], populate_existing=True
        )
        if content is None or content.daily_plan_id != source["daily_plan_id"]:
            raise LocalStorageError("日计划内容指针不一致")
        try:
            context_values = domain_service.daily_title_and_context(content)
        except Exception:
            raise LocalStorageError("日计划内容持久数据损坏") from None
        objectives = context_values["objectives"]
        process = context_values["process"]

    import uuid

    rid = (
        request_id
        if isinstance(request_id, str) and request_id
        else str(uuid.uuid4())
    )
    return domain_service.request_domain(
        session,
        runtime=runtime,
        profile_id=profile_id,
        daily_plan_id=source["daily_plan_id"],
        content_id=source["content_id"],
        content_version=source["content_version"],
        title=domain_contracts.domain_cache_title(title),
        objectives=objectives,
        process=process,
        grade=grade,
        request_id=rid,
    )




def get_business_operation(
    session: Session, *, profile_id: str, request_id: str
) -> dict:
    """Public weekly-plan operation projection; export actions stay D-owned."""
    with read_scope(session):
        row = operations.find_receipt(
            session, profile_id=profile_id, request_id=request_id
        )
        if row is None or row.action not in (
            "create",
            "save",
            "refresh",
            "confirm",
        ):
            raise LocalWeeklyOperationNotFound()
        return _finish_result(session, row, replayed=False)
