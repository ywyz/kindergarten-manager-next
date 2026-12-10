"""D2 W3 business input projection for the three daily AI tasks.

Engineering spec §2.2 / §9.1: the service, not the model, builds the immutable
input snapshot from local business data. Only the *actually sent* business
values form the dependency fingerprint, so an unrelated later change (school
name, reflection, global config version, personal guidance) never makes a
candidate look source-stale.

Rules implemented here (no network, no writing):

* ``daily_lesson_split`` — the saved raw lesson plan + this request's target
  grade; the six-field ``group_activity`` is the replaced target.
* ``daily_process_adapt`` — the current saved process + target grade + the
  current split-baseline *value* (business identity only; a reflection edit
  that only bumps the content version never changes it).
* ``daily_other_activities`` — plan date / week number / weekday / target
  grade / the persisted effective-calendar context with the ±7-day holiday
  window / the plan's class game-configuration revision / the saved
  collective-activity + four-board snapshot. Reflection, names, the whole raw
  lesson plan and server group/game ids are never included.

Calendar: the target day's effective state comes from the plan's term *current
persisted* revision (never a live recompute) and the plan header keeps its own
``week_number``/``weekday``. Holiday names come from the existing
``chinese_calendar`` library (offline, no network): only days the library
reports as an actual holiday *with a name* enter ``holiday_context``, so an
ordinary weekend (name ``None``) is never dressed up as a festival. When the
library's coverage does not reach a day of the window, the payload is not
silently presented as "no holiday": a coverage diagnostic is recorded on the
input record (server-side fact, returned with task detail) while the model
payload stays inside the frozen contract.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from types import SimpleNamespace
from datetime import date, timedelta
from typing import Any, Callable, Mapping

from sqlalchemy.orm import Session

from app.daily_process_contract import (
    DailyProcessContractError,
    normalize_daily_candidate,
    parse_explicit_adapt_instruction,
    resolve_explicit_adapt_target,
    source_stage_outline,
    split_classroom_scope,
)
from app.local.ai_provenance import resolve_baseline
from app.local.errors import (
    LocalAiInputEmpty,
    LocalAiInputInvalid,
    LocalStorageError,
    LocalValidationError,
)
from app.local.models import (
    LocalCalendarDay,
    LocalCalendarRevision,
    LocalClassGameHead,
    LocalClassGameRevision,
    LocalDailyPlan,
    LocalDailyPlanContent,
    LocalTerm,
)
from app.local import config_ai_contracts
from app.local.prompt_bundles import (
    TASK_TYPES,
    CandidateInvalid,
    canonical_json,
    validate_input,
)
from app.services.daily_plan_content import (
    ContentValidationError,
    parse_adopted_content,
)

INPUT_SCHEMA_VERSION = 1
HOLIDAY_WINDOW_DAYS = 7

_GRADES = ("small", "middle", "large")

# Keys that are server-owned identities and must never reach the model payload.
_ID_KEYS = ("group_id", "game_id")

# The four replaceable boards of the OTHER-activities candidate, in a fixed
# order so target hashes are stable.
_OTHER_BOARDS = (
    "morning_games",
    "morning_talk",
    "post_group_games",
    "afternoon_outdoor",
)

_OTHER_SECTION_LABELS = {
    "morning_games": "晨间活动",
    "morning_talk": "晨间谈话",
    "post_group_games": "活动后游戏",
    "afternoon_outdoor": "下午户外",
}


def _require_other_section(value: object) -> str:
    if value not in _OTHER_BOARDS:
        raise LocalValidationError("target_section 不是可生成的日计划栏目")
    return str(value)

_REFLECTION_FIELDS = (
    "theme",
    "objectives",
    "preparation",
    "key_points",
    "difficult_points",
    "process",
)

# 2026-12-09 adapt tasks send the whole collective activity as context.  The
# order is fixed so the dependency hash is stable.
_ADAPT_ACTIVITY_FIELDS = _REFLECTION_FIELDS


def _adapt_activity(group: Any) -> dict[str, str]:
    source = group if isinstance(group, dict) else {}
    return {
        key: source[key] if isinstance(source.get(key), str) else ""
        for key in _ADAPT_ACTIVITY_FIELDS
    }

HolidayProvider = Callable[[date], "tuple[bool, str | None]"]


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _default_holiday_provider(day: date) -> tuple[bool, str | None]:
    """Existing offline calendar library: ``(is_holiday, holiday_name)``.

    Imported lazily so the local layer keeps working when the optional
    dependency is absent; a missing library is reported as "no coverage" by
    the caller instead of guessing a holiday name.
    """
    import chinese_calendar as cc  # noqa: PLC0415

    return cc.get_holiday_detail(day)


def holiday_context(
    from_date: date,
    to_date: date,
    *,
    provider: HolidayProvider | None = None,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Return ``(holiday_context, coverage_diagnostic)`` for ``[from, to]``.

    Only a day the library reports as an actual holiday (``is_holiday``)
    *with* a name is included; an ordinary weekend (``name is None``) and a
    make-up workday (``is_holiday is False``) are not festivals. Days the
    library does not cover are listed in the diagnostic so the window is never
    silently claimed complete.
    """
    resolve = provider or _default_holiday_provider
    facts: list[dict[str, str]] = []
    uncovered: list[str] = []
    total = 0
    day = from_date
    while day <= to_date:
        total += 1
        try:
            is_holiday, name = resolve(day)
        except NotImplementedError:
            uncovered.append(day.isoformat())
        except Exception:  # noqa: BLE001 - a broken provider is "no coverage"
            uncovered.append(day.isoformat())
        else:
            if is_holiday is True and isinstance(name, str) and name.strip():
                facts.append({"date": day.isoformat(), "name": name})
        day += timedelta(days=1)
    if not uncovered:
        coverage_state = "full"
        note = ""
    elif len(uncovered) == total:
        coverage_state = "unknown"
        note = "该窗口超出日历库覆盖范围，未收录节日不代表当天没有节日"
    else:
        coverage_state = "partial"
        note = "部分日期超出日历库覆盖范围，未收录节日不代表当天没有节日"
    coverage: dict[str, Any] = {
        "from": from_date.isoformat(),
        "to": to_date.isoformat(),
        "coverage": coverage_state,
        "unknown_dates": uncovered,
        "note": note,
        "source": "chinese_calendar",
    }
    return facts, coverage


def _calendar_context(
    session: Session,
    plan: LocalDailyPlan,
    *,
    provider: HolidayProvider | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Target-day persisted state + the ±7 holiday window."""
    term = session.get(LocalTerm, plan.term_id)
    if term is None:
        raise LocalStorageError("计划所属学期缺失")
    revision = session.get(LocalCalendarRevision, term.current_calendar_revision_id)
    if revision is None or revision.term_id != term.id:
        raise LocalStorageError("当前日历修订缺失")
    row = session.get(LocalCalendarDay, (revision.id, plan.plan_date))
    effective_state = row.effective_state if row is not None else "unknown"
    facts, coverage = holiday_context(
        plan.plan_date - timedelta(days=HOLIDAY_WINDOW_DAYS),
        plan.plan_date + timedelta(days=HOLIDAY_WINDOW_DAYS),
        provider=provider,
    )
    context = {
        "effective_state": effective_state,
        "weekday": plan.weekday,
        "holiday_context": facts,
    }
    diagnostic = {
        "calendar_revision_id": revision.id,
        "target_day_state": effective_state,
        "target_day_row_present": row is not None,
        "holiday_window": coverage,
    }
    return context, diagnostic


def _game_config(
    session: Session, class_id: str
) -> tuple[dict[str, Any], str, str]:
    head = session.get(LocalClassGameHead, class_id)
    if head is None:
        raise LocalStorageError("班级游戏配置缺失")
    revision = session.get(LocalClassGameRevision, head.current_revision_id)
    if revision is None or revision.class_id != class_id:
        raise LocalStorageError("班级游戏配置修订缺失")
    payload = revision.payload_json
    config = {
        "locations": list(payload.get("locations") or []),
        "game_scope": payload.get("game_scope"),
        "guidance": payload.get("guidance"),
    }
    return config, revision.id, revision.payload_hash


def _baseline_reference(
    session: Session, plan: LocalDailyPlan, content: LocalDailyPlanContent
) -> tuple[str | None, Any]:
    """The current split-baseline *source identity* and value.

    Engineering spec §2.2: the adapt dependency is the current process, this
    request's grade and the **current baseline source reference** — the
    ``baseline_candidate_id`` of the content's provenance row, not merely a
    hash of the baseline text. Two adopted split candidates can carry identical
    process text but different sources, so the identity must be part of the
    dependency. Old D1 content has no provenance row and a ``null`` baseline,
    which is legal ("no baseline"). Corrupt combinations are storage errors and
    are never downgraded to "no baseline".

    W4 moved the actual validation into the shared
    :mod:`app.local.ai_provenance` module so the daily-plan read/save/export
    chain and this projection agree on exactly what a legal baseline is (the
    value must equal the referenced split candidate's raw model process).
    """
    return resolve_baseline(session, plan, content)


def _strip_ids(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_ids(item)
            for key, item in value.items()
            if key not in _ID_KEYS
        }
    if isinstance(value, list):
        return [_strip_ids(item) for item in value]
    return value


def _snapshot(content: LocalDailyPlanContent) -> tuple[dict[str, Any], dict[str, Any]]:
    """The saved collective-activity + four-board snapshot without ids.

    Returns ``(snapshot, boards)`` where ``boards`` holds the canonical
    replaceable values used for the target hashes.
    """
    try:
        model = parse_adopted_content(content.adopted_content)
    except ContentValidationError:
        raise LocalStorageError("计划内容无法解析") from None
    dumped = model.model_dump(exclude_none=True)
    snapshot: dict[str, Any] = {}
    group_activity = _strip_ids(dumped.get("group_activity"))
    snapshot["group_activity"] = group_activity or None
    for board in ("morning_games", "morning_talk", "post_group_games", "afternoon_outdoor"):
        if board in dumped:
            snapshot[board] = _strip_ids(dumped[board])
    boards: dict[str, Any] = {
        "group_activity": group_activity or None,
    }
    for board in _OTHER_BOARDS:
        boards[board] = snapshot.get(board)
    return snapshot, boards


@dataclass(frozen=True)
class ProjectedInput:
    """One immutable input projection for a task submission."""

    task_type: str
    target_grade: str
    payload: dict[str, Any]
    dependencies: dict[str, Any]
    dependency_hash: str
    target_hashes: dict[str, str]
    source_excerpt: dict[str, Any]

    def as_row_kwargs(self) -> dict[str, Any]:
        return {
            "payload_json": self.payload,
            "dependencies_json": self.dependencies,
            "dependency_hash": self.dependency_hash,
            "target_hashes_json": self.target_hashes,
        }


def _require_grade(value: object) -> str:
    if value not in _GRADES:
        raise LocalValidationError("target_grade 必须是小班/中班/大班之一")
    return str(value)


def _require_non_empty(text: object, label: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise LocalAiInputEmpty(f"{label}为空，无法发起该 AI 操作")
    return text


def _validated(task_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return validate_input(task_type, payload)
    except CandidateInvalid as exc:
        raise LocalAiInputInvalid(f"AI 输入不合契约：{exc}")


def project_input(
    session: Session,
    *,
    plan: LocalDailyPlan,
    content: LocalDailyPlanContent,
    task_type: str,
    target_grade: object,
    holiday_provider: HolidayProvider | None = None,
    base_candidate_id: str | None = None,
    revision_instruction: str | None = None,
    implementation_materials: str | None = None,
    target_section: str | None = None,
    source_candidate_id: str | None = None,
    include_adapt_activity: bool = True,
    include_split_boundary: int = 0,
    include_adapt_source: int = 0,
    allow_advanced_split_version: bool = False,
) -> ProjectedInput:
    """Build the immutable input projection for one task submission.

    ``include_adapt_activity=False`` is only used when re-projecting a
    historical adapt input that predates the 2026-12-09 six-column context;
    its payload and dependency hash stay byte-for-byte compatible.
    """
    if task_type not in TASK_TYPES:
        raise LocalValidationError("不支持的日任务类型")
    grade = _require_grade(target_grade)
    target_section_value = (
        _require_other_section(target_section)
        if target_section is not None
        else None
    )
    effective_revision_instruction = revision_instruction
    if target_section_value is not None and task_type != "daily_other_activities":
        raise LocalValidationError("target_section 只适用于其他活动生成")
    if source_candidate_id is not None and task_type != "daily_process_adapt":
        raise LocalValidationError("source_candidate_id 只适用于过程适龄调整")
    if source_candidate_id is not None and base_candidate_id is not None:
        raise LocalValidationError("不能同时引用拆分来源和适龄原候选")

    if task_type == "daily_lesson_split":
        raw = _require_non_empty(content.raw_lesson_plan, "原始教案")
        payload = {"raw_lesson_plan": raw, "grade": grade}
        dependencies = {"raw_lesson_plan": raw, "grade": grade}
        if include_split_boundary:
            # Server-only marker for the generation-specific lesson-body
            # boundary instruction.  Revision 1/2/3 are previously frozen
            # rules; new tasks use revision 4 with the read-only outline.
            revision = int(include_split_boundary)
            dependencies["split_boundary_revision"] = revision
            if revision >= 4:
                outline = source_stage_outline(raw)
                if outline:
                    payload["source_outline"] = outline
                    dependencies["source_outline"] = outline
            if revision >= 5:
                scope = split_classroom_scope(raw)
                if scope is not None:
                    classroom_text, post_text = scope
                    payload["classroom_process_text"] = classroom_text
                    dependencies["classroom_process_text"] = classroom_text
                    if post_text:
                        payload["post_lesson_text"] = post_text
                        dependencies["post_lesson_text"] = post_text
        boards = _strip_ids(
            parse_adopted_content(content.adopted_content).model_dump(exclude_none=True)
        )
        group_activity = boards.get("group_activity") or None
        target_hashes = {"group_activity": _digest(group_activity)}
        excerpt = {"raw_lesson_plan": raw}
    elif task_type == "daily_process_adapt":
        if source_candidate_id is not None:
            from app.local.models import LocalAICandidate

            source = session.get(LocalAICandidate, source_candidate_id)
            if (
                source is None
                or source.daily_plan_id != plan.id
                or source.source_kind != "daily_plan"
                or source.task_type != "daily_lesson_split"
            ):
                raise LocalValidationError("拆分来源候选不属于当前计划或任务类型")
            source_raw = dict(source.raw_candidate_json or {})
            source_group = source_raw.get("group_activity")
            source_process = (
                source_group.get("process")
                if isinstance(source_group, dict)
                else None
            )
            source_process = _require_non_empty(
                source_process, "拆分候选过程"
            )
            from app.local.models import LocalAIInput

            source_input = session.get(LocalAIInput, source.input_id)
            if (
                source_input is None
                or source_input.task_type != "daily_lesson_split"
                or source_input.source_kind != "daily_plan"
                or source_input.daily_plan_id != plan.id
            ):
                raise LocalValidationError("拆分来源候选输入不可用")
            if source_input.target_grade != grade:
                raise LocalValidationError("拆分来源候选的目标年级与本次适龄不一致")
            if source_input.content_version != content.version:
                # A normal save of the auto-filled split draft advances only
                # the content version; the caller that proved the saved split
                # group is still this candidate's business output may accept
                # that newer version. Any other version stays a source change.
                if (
                    not allow_advanced_split_version
                    or content.version < source_input.content_version
                ):
                    raise LocalValidationError(
                        "拆分来源候选绑定的保存内容版本已变化"
                    )
            source_projected = project_input(
                session,
                plan=plan,
                content=content,
                task_type="daily_lesson_split",
                target_grade=source_input.target_grade,
                holiday_provider=holiday_provider,
                include_split_boundary=int(
                    dict(
                        getattr(source_input, "dependencies_json", None) or {}
                    ).get("split_boundary_revision")
                    or 0
                ),
            )
            if source_projected.dependency_hash != source_input.dependency_hash:
                raise LocalValidationError("拆分来源候选的真实来源已变化")
            activity = _adapt_activity(source_group)
            payload = {
                "process_source": source_process,
                "grade": grade,
                "split_baseline_process": source_process,
            }
            dependencies = {
                "process_source": source_process,
                "grade": grade,
                "source_split_candidate_id": source_candidate_id,
                "source_split_candidate_process": source_process,
                "source_split_content_version": source_input.content_version,
                "source_split_dependency_hash": source_input.dependency_hash,
                "source_split_target_grade": source_input.target_grade,
                "split_baseline": {
                    "group_activity_process": source_process,
                },
                "pre_adoption_split": True,
            }
            if include_adapt_activity:
                payload["activity"] = activity
                dependencies["activity"] = activity
                dependencies["adapt_protocol"] = (
                    "stage_v3"
                    if int(include_adapt_source) >= 5
                    else "stage_v2"
                )
            if include_adapt_source:
                source_raw = dict(source_input.payload_json or {}).get(
                    "raw_lesson_plan"
                )
                if not isinstance(source_raw, str):
                    source_raw = ""
                payload["raw_lesson_plan"] = source_raw
                dependencies["raw_lesson_plan"] = source_raw
                dependencies["adapt_source_revision"] = int(include_adapt_source)
            if revision_instruction is not None:
                payload["revision_instruction"] = revision_instruction
                dependencies["revision_instruction"] = revision_instruction
            target_hashes = {"process": _digest(source_process)}
            excerpt = {
                "process": source_process,
                "source_split_candidate_id": source_candidate_id,
                "source_split_candidate_process": source_process,
            }
            if revision_instruction is not None:
                excerpt["revision_instruction"] = revision_instruction
        else:
            dumped = parse_adopted_content(content.adopted_content).model_dump(
                exclude_none=True
            )
            group = dumped.get("group_activity") or {}
            process = group.get("process")
            process = _require_non_empty(process, "活动过程")
            baseline_candidate_id, baseline = _baseline_reference(
                session, plan, content
            )
            payload = {"process_source": process, "grade": grade}
            dependencies = {
                "process_source": process,
                "grade": grade,
                "baseline_candidate_id": baseline_candidate_id,
                "split_baseline": baseline,
            }
            if include_adapt_activity:
                activity = _adapt_activity(group)
                payload["activity"] = activity
                dependencies["activity"] = activity
                dependencies["adapt_protocol"] = (
                    "stage_v3"
                    if int(include_adapt_source) >= 5
                    else "stage_v2"
                )
            if include_adapt_source:
                raw_source = getattr(content, "raw_lesson_plan", "")
                if not isinstance(raw_source, str):
                    raw_source = ""
                payload["raw_lesson_plan"] = raw_source
                dependencies["raw_lesson_plan"] = raw_source
                dependencies["adapt_source_revision"] = int(include_adapt_source)
            baseline_process = (
                baseline.get("group_activity_process")
                if isinstance(baseline, dict)
                else None
            )
            if isinstance(baseline_process, str) and baseline_process.strip():
                payload["split_baseline_process"] = baseline_process
            if revision_instruction is not None:
                payload["revision_instruction"] = revision_instruction
                dependencies["revision_instruction"] = revision_instruction
            base_process: str | None = None
            if base_candidate_id is not None:
                from app.local.models import LocalAICandidate

                candidate = session.get(LocalAICandidate, base_candidate_id)
                if (
                    candidate is None
                    or candidate.daily_plan_id != plan.id
                    or candidate.source_kind != "daily_plan"
                    or candidate.task_type != "daily_process_adapt"
                ):
                    raise LocalValidationError("原候选不属于当前计划或任务类型")
                raw = dict(candidate.raw_candidate_json or {})
                raw_process = raw.get("process")
                if not isinstance(raw_process, str):
                    group = raw.get("group_activity")
                    raw_process = (
                        group.get("process") if isinstance(group, dict) else None
                    )
                if not isinstance(raw_process, str) or raw_process.strip() == "":
                    raise LocalValidationError("原候选正文不可用")
                base_process = raw_process
                payload["base_candidate_process"] = base_process
                dependencies["base_candidate_id"] = base_candidate_id
                dependencies["base_candidate_process"] = base_process
            target_hashes = {"process": _digest(process)}
            excerpt = {
                "process": process,
                "baseline_candidate_id": baseline_candidate_id,
                "split_baseline": baseline,
            }
            if revision_instruction is not None:
                excerpt["revision_instruction"] = revision_instruction
            if base_candidate_id is not None:
                excerpt["base_candidate_id"] = base_candidate_id
                excerpt["base_candidate_process"] = base_process
    elif task_type == "daily_other_activities":
        context, calendar_diagnostic = _calendar_context(
            session, plan, provider=holiday_provider
        )
        game_config, game_revision_id, game_payload_hash = _game_config(
            session, plan.class_id
        )
        snapshot, boards = _snapshot(content)
        payload = {
            "plan_date": plan.plan_date.isoformat(),
            "week_number": plan.week_number,
            "calendar_context": context,
            "game_config": game_config,
            "daily_plan_snapshot": snapshot,
            "target_grade": grade,
        }
        dependencies = {
            "plan_date": plan.plan_date.isoformat(),
            "week_number": plan.week_number,
            "weekday": plan.weekday,
            "target_grade": grade,
            "calendar_context": context,
            "game_revision_id": game_revision_id,
            "game_payload_hash": game_payload_hash,
            "game_config": game_config,
            "daily_plan_snapshot": snapshot,
        }
        if target_section_value is not None:
            # A targeted section is independent: unrelated boards must not
            # invalidate or dirty its source fingerprint.
            dependencies["daily_plan_snapshot"] = {
                "group_activity": snapshot.get("group_activity"),
                target_section_value: snapshot.get(target_section_value),
            }
        target_hashes = {
            board: _digest(boards.get(board)) for board in _OTHER_BOARDS
        }
        excerpt = {
            "plan_date": plan.plan_date.isoformat(),
            "game_revision_id": game_revision_id,
            "holiday_context": context["holiday_context"],
        }
        if target_section_value is not None:
            label = _OTHER_SECTION_LABELS[target_section_value]
            prefix = (
                f"本次只生成「{label}」栏目；只返回该栏目，"
                "其他三个栏目不得生成或修改。"
            )
            if revision_instruction is not None:
                effective_revision_instruction = (
                    f"{prefix}\n教师定向要求：{revision_instruction}"
                )
            else:
                effective_revision_instruction = prefix
            dependencies["target_section"] = target_section_value
            dependencies["teacher_revision_instruction"] = revision_instruction
            target_hashes = {
                target_section_value: _digest(
                    boards.get(target_section_value)
                )
            }
            excerpt["target_section"] = target_section_value
    else:  # daily_reflection_generate
        materials = _require_non_empty(implementation_materials, "活动实施材料")
        if len(materials) > 5000:
            raise LocalValidationError("活动实施材料超过长度上限")
        snapshot, _boards = _snapshot(content)
        group = snapshot.get("group_activity") or {}
        plan_group = {
            key: group.get(key) if isinstance(group.get(key), str) else ""
            for key in _REFLECTION_FIELDS
        }
        dumped = parse_adopted_content(content.adopted_content).model_dump(
            exclude_none=True
        )
        current_reflection = dumped.get("reflection") or ""
        payload = {
            "plan_date": plan.plan_date.isoformat(),
            "week_number": plan.week_number,
            "weekday": plan.weekday,
            "target_grade": grade,
            "plan_snapshot": {"group_activity": plan_group},
            "implementation_materials": materials,
        }
        dependencies = {
            "plan_date": plan.plan_date.isoformat(),
            "week_number": plan.week_number,
            "weekday": plan.weekday,
            "target_grade": grade,
            "plan_snapshot": payload["plan_snapshot"],
            "implementation_materials": materials,
        }
        if revision_instruction is not None:
            payload["revision_instruction"] = revision_instruction
            payload["current_reflection"] = current_reflection
            dependencies["revision_instruction"] = revision_instruction
            dependencies["current_reflection"] = current_reflection
        target_hashes = {"reflection": _digest(current_reflection)}
        excerpt = {
            "plan_date": plan.plan_date.isoformat(),
            "week_number": plan.week_number,
            "weekday": plan.weekday,
            "target_grade": grade,
            "plan_snapshot": payload["plan_snapshot"],
            "implementation_materials": materials,
        }
        if revision_instruction is not None:
            excerpt["revision_instruction"] = revision_instruction
            excerpt["current_reflection"] = current_reflection
    if task_type not in (
        "daily_process_adapt",
        "daily_reflection_generate",
    ) and effective_revision_instruction is not None:
        payload["revision_instruction"] = effective_revision_instruction
        dependencies["revision_instruction"] = effective_revision_instruction
        excerpt["revision_instruction"] = effective_revision_instruction
    if task_type not in (
        "daily_process_adapt",
        "daily_reflection_generate",
    ) and base_candidate_id is not None:
        from app.local.models import LocalAICandidate

        candidate = session.get(LocalAICandidate, base_candidate_id)
        if (
            candidate is None
            or candidate.daily_plan_id != plan.id
            or candidate.source_kind != "daily_plan"
            or candidate.task_type != task_type
        ):
            raise LocalValidationError("原候选不属于当前计划或任务类型")
        dependencies["base_candidate_id"] = base_candidate_id
        excerpt["base_candidate_id"] = base_candidate_id
        base_candidate = normalize_daily_candidate(
            task_type, _strip_ids(dict(candidate.raw_candidate_json or {}))
        )
        payload["base_candidate"] = base_candidate
    if task_type == "daily_process_adapt" and effective_revision_instruction is not None:
        try:
            explicit = parse_explicit_adapt_instruction(
                effective_revision_instruction
            )
            if explicit is not None:
                resolve_explicit_adapt_target(
                    str(payload.get("process_source") or ""), explicit
                )
        except DailyProcessContractError as exc:
            raise LocalValidationError(str(exc)) from None
    clean = _validated(task_type, payload)
    business = business_dependency_view(dependencies)
    dependencies = dict(dependencies)
    if task_type == "daily_other_activities":
        dependencies["_diagnostics"] = calendar_diagnostic
    return ProjectedInput(
        task_type=task_type,
        target_grade=grade,
        payload=clean,
        dependencies=dependencies,
        # The fingerprint covers only the actually sent business values, so a
        # server-side coverage diagnostic never makes a candidate source-stale.
        dependency_hash=_digest(business),
        target_hashes=target_hashes,
        source_excerpt=excerpt,
    )


def business_dependency_view(dependencies: dict[str, Any]) -> dict[str, Any]:
    """The dependency object without server-side diagnostics (hash input)."""
    return {key: value for key, value in dependencies.items() if not key.startswith("_")}


def project_config_input(
    *,
    source_text: str,
    class_id: str,
    config_version: int,
) -> dict[str, Any]:
    """Project the pasted class-game text for the formal AI task lifecycle.

    The input is text-only; the current class/config version is bound so a
    task cannot be claimed after an unrelated settings update silently moved
    the target.  No daily-plan content or candidate is involved.
    """
    payload = config_ai_contracts.validate_input({"source_text": source_text})
    dependencies = {
        "class_id": class_id,
        "config_version": config_version,
        "source_text": source_text,
    }
    return {
        "payload": payload,
        "dependencies": dependencies,
        "dependency_hash": _digest(business_dependency_view(dependencies)),
        "target_hashes": {},
        "source_excerpt": {
            "class_id": class_id,
            "config_version": config_version,
        },
    }


def dependency_matches(
    session: Session,
    *,
    plan: LocalDailyPlan,
    content: LocalDailyPlanContent,
    input_row: Any,
    holiday_provider: HolidayProvider | None = None,
    allow_advanced_split_version: bool = False,
) -> bool:
    """True when the current plan/content still projects to this input's hash.

    The single shared source validator used by task claim/retry and by W4
    candidate applicability: only the actually sent business values matter, so
    an unrelated change (reflection, name, global config version) keeps the
    input valid while a real source change (raw text, process, calendar,
    game revision, boards) breaks it.
    """
    try:
        payload = dict(getattr(input_row, "payload_json", None) or {})
        dependencies = dict(getattr(input_row, "dependencies_json", None) or {})
        projected = project_input(
            session,
            plan=plan,
            content=content,
            task_type=input_row.task_type,
            target_grade=input_row.target_grade,
            holiday_provider=holiday_provider,
            base_candidate_id=dependencies.get("base_candidate_id"),
            revision_instruction=dependencies.get(
                "teacher_revision_instruction",
                payload.get("revision_instruction"),
            ),
            implementation_materials=payload.get("implementation_materials"),
            target_section=dependencies.get("target_section"),
            source_candidate_id=dependencies.get("source_split_candidate_id"),
            include_adapt_activity=(
                input_row.task_type != "daily_process_adapt"
                or "activity" in payload
            ),
            include_split_boundary=int(
                dependencies.get("split_boundary_revision") or 0
            ),
            include_adapt_source=int(
                dependencies.get("adapt_source_revision") or 0
            ),
            allow_advanced_split_version=allow_advanced_split_version,
        )

    except (LocalValidationError, LocalStorageError, CandidateInvalid, ValueError):
        return False
    return projected.dependency_hash == input_row.dependency_hash


def daily_reflection_missing_boards(content: Any) -> list[str]:
    """Activity boards that still have no content for the one-day reflection.

    The one-day reflection may only be generated when every activity of the
    day has been filled in (frontend and backend enforce the same board
    rule): otherwise the model would have to invent the missing parts of an
    already-happened day. Returns the missing board labels in display order;
    an empty list means the gate passes.
    """
    try:
        dumped = parse_adopted_content(content.adopted_content).model_dump(
            exclude_none=True
        )
    except ContentValidationError:
        return ["计划内容"]

    def _text(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    def _game_names(games: Any) -> bool:
        if not isinstance(games, list):
            return False
        return any(
            _text(game.get("name")) for game in games if isinstance(game, dict)
        )

    def _groups_filled(groups: Any, extra_fields: tuple[str, ...]) -> bool:
        if not isinstance(groups, list) or not groups:
            return False
        for group in groups:
            if not isinstance(group, dict):
                continue
            if _game_names(group.get("games")) or _text(group.get("focus_guidance")):
                return True
            if any(_text(group.get(field)) for field in extra_fields):
                return True
        return False

    missing: list[str] = []
    if not _groups_filled(
        dumped.get("morning_games"),
        ("shared_objectives", "guidance_points"),
    ):
        missing.append("晨间活动")
    talk = dumped.get("morning_talk")
    if not isinstance(talk, dict) or (
        _text(talk.get("topic")) == "" and _text(talk.get("questions")) == ""
    ):
        missing.append("晨间谈话")
    group = dumped.get("group_activity")
    if not isinstance(group, dict) or not any(
        _text(group.get(field))
        for field in (
            "theme",
            "objectives",
            "preparation",
            "key_points",
            "difficult_points",
            "process",
        )
    ):
        missing.append("集体活动")
    if not _groups_filled(
        dumped.get("post_group_games"),
        ("objectives", "guidance", "support_strategy"),
    ):
        missing.append("活动后游戏")
    afternoon = dumped.get("afternoon_outdoor")
    if not isinstance(afternoon, dict) or (
        _text(afternoon.get("area")) == ""
        and not _game_names(afternoon.get("games"))
        and _text(afternoon.get("observation_focus")) == ""
        and _text(afternoon.get("objectives")) == ""
        and _text(afternoon.get("guidance")) == ""
        and _text(afternoon.get("support_strategy")) == ""
    ):
        missing.append("下午户外")
    return missing


def candidate_replaced_targets(
    task_type: str,
    dependencies_json: Mapping[str, Any],
    candidate_raw: Mapping[str, Any],
) -> dict[str, Any]:
    """Generation-time pre-states of the values this candidate may replace.

    Only task types whose replaceable value is *also* part of the dependency
    fingerprint need a pre-state restore: other-activities (the board values
    inside ``daily_plan_snapshot``) and a targeted reflection revision
    (``current_reflection``). The adapt process is deliberately excluded —
    the process is an input too, and a changed process is a real source
    change (spec §9.3-4). An empty result means "nothing to restore".
    """
    deps = dependencies_json if isinstance(dependencies_json, Mapping) else {}
    raw = candidate_raw if isinstance(candidate_raw, Mapping) else {}
    if task_type == "daily_other_activities":
        snapshot = deps.get("daily_plan_snapshot")
        if not isinstance(snapshot, Mapping):
            return {}
        target = deps.get("target_section")
        if isinstance(target, str) and target in _OTHER_BOARDS:
            return {target: snapshot.get(target)}
        return {
            board: snapshot.get(board)
            for board in _OTHER_BOARDS
            if raw.get(board) is not None
        }
    if task_type == "daily_reflection_generate":
        # Without a revision instruction the reflection is never part of the
        # dependency fingerprint, so the plain dependency check already stays
        # valid and no restore is needed.
        if "current_reflection" not in deps:
            return {}
        return {"reflection": deps.get("current_reflection")}
    return {}


def candidate_target_applied(
    session: Session,
    *,
    plan: LocalDailyPlan,
    content: LocalDailyPlanContent,
    candidate: Any,
    input_row: Any,
    holiday_provider: HolidayProvider | None = None,
) -> bool:
    """True when the candidate was already applied with no further edit.

    The direct-fill flow writes the generated boards/reflection into the
    teacher's draft and a normal save stores them as a new version. The saved
    value then differs from the generation-time pre-state *only* because the
    candidate's own output replaced it, which must not be misread as a real
    source change: the candidate stays adoptable (the adoption then recognises
    identical content and commits no new version). A board that was blank at
    generation time has absence as its legitimate frozen pre-state, so the
    first direct fill of an initially empty board keeps the candidate
    adoptable too.

    Strictly protected states stay protected: any *other* dependency change
    (raw lesson, collective activity, calendar, game configuration, plan
    date/grade, instruction, implementation materials) fails the restored
    re-projection, and a replaceable target that now differs from the
    candidate's own output is a concurrent teacher edit. Both keep the
    candidate view-only.
    """
    task_type = input_row.task_type
    deps = dict(input_row.dependencies_json or {})
    raw = dict(candidate.raw_candidate_json or {})
    replaced = candidate_replaced_targets(task_type, deps, raw)
    if not replaced:
        return False
    try:
        dumped = parse_adopted_content(content.adopted_content).model_dump(
            exclude_none=True
        )
    except ContentValidationError:
        return False
    # The current replaceable values must equal the candidate's own output
    # (server-owned ids excluded): otherwise a real edit happened.
    for key, pre_state in replaced.items():
        candidate_value = raw.get(key)
        if candidate_value is None:
            return False
        if task_type == "daily_reflection_generate" and key == "reflection":
            if dumped.get("reflection") != candidate_value:
                return False
            continue
        current_value = _strip_ids(dumped.get(key))
        if canonical_json(current_value) != canonical_json(_strip_ids(candidate_value)):
            return False
    synthetic_adopted = dict(content.adopted_content or {})
    for key, pre_state in replaced.items():
        if isinstance(pre_state, (dict, list)) or (
            isinstance(pre_state, str) and pre_state.strip()
        ):
            synthetic_adopted[key] = pre_state
        else:
            # A blank board's frozen generation-time pre-state is its
            # absence; restore exactly that instead of a placeholder.
            synthetic_adopted.pop(key, None)
    # A plain value view over the projection inputs: never a copy of (or a
    # write into) the ORM entity, and never a mutation of the live content.
    view = SimpleNamespace(
        raw_lesson_plan=content.raw_lesson_plan,
        adopted_content=synthetic_adopted,
        version=content.version,
    )
    return dependency_matches(
        session,
        plan=plan,
        content=view,
        input_row=input_row,
        holiday_provider=holiday_provider,
    )


def source_excerpt(
    task_type: str,
    payload: dict[str, Any],
    dependencies: dict[str, Any],
) -> dict[str, Any]:
    """The minimal real source a candidate depends on, for candidate detail.

    Returned only through candidate detail (never a list or a log) and never
    carries another task's material: split -> raw lesson plan; adapt -> the
    current process plus the split-baseline source identity; other activities
    -> plan date / game revision / holiday window (no reflection, no names, no
    whole raw lesson plan).
    """
    payload = payload if isinstance(payload, dict) else {}
    dependencies = dependencies if isinstance(dependencies, dict) else {}
    if task_type == "daily_lesson_split":
        return {"raw_lesson_plan": payload.get("raw_lesson_plan")}
    if task_type == "daily_process_adapt":
        excerpt = {
            "process": payload.get("process_source"),
            "baseline_candidate_id": dependencies.get("baseline_candidate_id"),
            "split_baseline": dependencies.get("split_baseline"),
        }
        if payload.get("revision_instruction") is not None:
            excerpt["revision_instruction"] = payload.get("revision_instruction")
        if dependencies.get("base_candidate_id") is not None:
            excerpt["base_candidate_id"] = dependencies.get("base_candidate_id")
        if dependencies.get("source_split_candidate_id") is not None:
            excerpt["source_split_candidate_id"] = dependencies.get(
                "source_split_candidate_id"
            )
            excerpt["source_split_candidate_process"] = dependencies.get(
                "source_split_candidate_process"
            )
        return excerpt
    if task_type == "daily_reflection_generate":
        excerpt = {
            "plan_date": payload.get("plan_date"),
            "week_number": payload.get("week_number"),
            "weekday": payload.get("weekday"),
            "target_grade": payload.get("target_grade"),
            "plan_snapshot": dependencies.get("plan_snapshot"),
            "implementation_materials": payload.get("implementation_materials"),
        }
        if payload.get("revision_instruction") is not None:
            excerpt["revision_instruction"] = payload.get("revision_instruction")
        return excerpt
    calendar = payload.get("calendar_context")
    holiday = calendar.get("holiday_context") if isinstance(calendar, dict) else None
    return {
        "plan_date": payload.get("plan_date"),
        "week_number": payload.get("week_number"),
        "target_grade": payload.get("target_grade"),
        # The actual activity / game-configuration material this candidate was
        # generated from, so a teacher can check what was really used (W4 R05).
        "calendar_context": calendar if isinstance(calendar, dict) else None,
        "game_revision_id": dependencies.get("game_revision_id"),
        "game_config": dependencies.get("game_config"),
        "daily_plan_snapshot": dependencies.get("daily_plan_snapshot"),
        "holiday_context": holiday if isinstance(holiday, list) else [],
        "target_section": dependencies.get("target_section"),
    }


def calendar_coverage_warning(dependencies: dict[str, Any]) -> dict[str, Any] | None:
    """Safe, material-free warning when the holiday window is not fully known.

    Returns ``None`` for a fully covered window (nothing to warn about) and a
    small dict otherwise so a task detail can tell the teacher that a missing
    holiday entry does not mean there is no festival. Never carries lesson
    material, only dates / a coverage state / a fixed note.
    """
    diagnostics = dependencies.get("_diagnostics")
    if not isinstance(diagnostics, dict):
        return None
    window = diagnostics.get("holiday_window")
    if not isinstance(window, dict):
        return None
    coverage = window.get("coverage")
    if coverage not in ("partial", "unknown"):
        return None
    return {
        "coverage": coverage,
        "unknown_dates": list(window.get("unknown_dates") or []),
        "note": window.get("note") or "",
    }


__all__ = [
    "INPUT_SCHEMA_VERSION",
    "HOLIDAY_WINDOW_DAYS",
    "ProjectedInput",
    "business_dependency_view",
    "calendar_coverage_warning",
    "candidate_replaced_targets",
    "candidate_target_applied",
    "dependency_matches",
    "source_excerpt",
    "holiday_context",
    "project_input",
]
