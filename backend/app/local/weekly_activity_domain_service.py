"""Weekly activity-domain judgement on the formal AI task lifecycle.

A saved daily collective-activity title may omit its five-domain label.  The
weekly plan needs "领域：活动名称", so an unlabelled title is judged by the
model once per stable source identity.  The result is cached in a local table
keyed by (profile, daily plan, content id, content version, content hash,
title), so reopening the week or re-importing the same source never pays for
another request, and a later edit to the title/plan gets its own judgement.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ids import new_opaque_id
from app.local import ai_inputs, ai_task_service, weekly_activity_domain_contracts
from app.local.errors import LocalAiNotFound, LocalValidationError
from app.local.models import (
    LocalAITask,
    LocalAIInput,
    LocalAICandidate,
    LocalActivityDomainJudgement,
)
from app.local.tx import begin_immediate, read_scope, rollback


TASK_TYPE = weekly_activity_domain_contracts.TASK_TYPE
SOURCE_KIND = weekly_activity_domain_contracts.SOURCE_KIND
OP_CREATE = "weekly_activity_domain_create"


def cached_domain(
    session: Session,
    *,
    profile_id: str,
    daily_plan_id: str,
    content_id: str,
    content_version: int,
    title: str,
) -> str | None:
    """The already-judged domain for this exact stable source, if any."""
    row = session.scalars(
        select(LocalActivityDomainJudgement).where(
            LocalActivityDomainJudgement.profile_id == profile_id,
            LocalActivityDomainJudgement.daily_plan_id == daily_plan_id,
            LocalActivityDomainJudgement.content_id == content_id,
            LocalActivityDomainJudgement.content_version == content_version,
            LocalActivityDomainJudgement.title == title,
        )
    ).first()
    return row.domain if row is not None else None


def _store_domain(
    session: Session,
    *,
    profile_id: str,
    daily_plan_id: str,
    content_id: str,
    content_version: int,
    title: str,
    domain: str,
    candidate_id: str | None,
) -> None:
    existing = cached_domain(
        session,
        profile_id=profile_id,
        daily_plan_id=daily_plan_id,
        content_id=content_id,
        content_version=content_version,
        title=title,
    )
    if existing is not None:
        return
    session.add(
        LocalActivityDomainJudgement(
            id=new_opaque_id(),
            profile_id=profile_id,
            daily_plan_id=daily_plan_id,
            content_id=content_id,
            content_version=content_version,
                title=title,
            domain=domain,
            candidate_id=candidate_id,
            source_revision=content_version,
            created_at=ai_task_service._now(),
        )
    )
    session.flush()


def project_domain_input(
    *,
    title: str,
    objectives: str | None,
    process: str | None,
    grade: str,
) -> dict[str, Any]:
    """Immutable input for one title/context domain judgement."""
    payload = weekly_activity_domain_contracts.validate_input(
        {"title": title, "objectives": objectives, "process": process, "grade": grade}
    )
    dependencies = dict(payload)
    return {
        "payload": payload,
        "dependencies": dependencies,
        "dependency_hash": _digest(dependencies),
        "target_hashes": {},
    }


def _digest(value: Any) -> str:
    import hashlib
    import json

    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        .encode("utf-8")
    ).hexdigest()


def _alive_task(
    session: Session, *,
    profile_id: str,
    daily_plan_id: str,
    content_id: str,
) -> LocalAITask | None:
    return session.scalars(
        select(LocalAITask)
        .where(
            LocalAITask.profile_id == profile_id,
            LocalAITask.source_kind == SOURCE_KIND,
            LocalAITask.daily_plan_id == daily_plan_id,
            LocalAITask.task_type == TASK_TYPE,
            LocalAITask.status.in_(ai_task_service.LIVE_STATUSES),
        )
        .order_by(LocalAITask.created_at.desc())
    ).first()


def daily_title_and_context(content: Any) -> dict[str, Any]:
    """The exact title/context of one saved daily content version."""
    from app.services.daily_plan_content import parse_adopted_content

    adopted = parse_adopted_content(content.adopted_content).model_dump(
        exclude_none=True
    )
    activity = adopted.get("group_activity") or {}
    return {
        "title": activity.get("theme"),
        "objectives": activity.get("objectives"),
        "process": activity.get("process"),
    }


def source_still_matches(content: Any, input_row: LocalAIInput) -> bool:
    """True only while the frozen daily content still has this exact title."""
    try:
        current = daily_title_and_context(content)
    except Exception:  # noqa: BLE001 - unreadable content is not claimable
        return False
    payload = dict(input_row.payload_json or {})
    # Compare through the same bounded projection the input was built with.
    return (
        content.version == input_row.content_version
        and content.id == input_row.content_id
        and weekly_activity_domain_contracts.domain_cache_title(
            current["title"]
        ) == payload.get("title")
        and weekly_activity_domain_contracts._bounded(
            current["objectives"],
            weekly_activity_domain_contracts.MAX_OBJECTIVES_CHARS,
        ) == payload.get("objectives")
        and weekly_activity_domain_contracts._bounded(
            current["process"],
            weekly_activity_domain_contracts.MAX_PROCESS_CHARS,
        ) == payload.get("process")
    )


def commit_candidate_domain(
    session: Session,
    *,
    profile_id: str,
    input_row: LocalAIInput,
    candidate_id: str,
    domain: str,
) -> None:
    """Persist a paid judgement under its exact frozen source identity."""
    if input_row.daily_plan_id is None or input_row.content_id is None:
        raise LocalValidationError("领域任务缺少日来源身份")
    if input_row.content_version is None:
        raise LocalValidationError("领域任务缺少内容版本")
    payload = dict(input_row.payload_json or {})
    title = payload.get("title")
    if not isinstance(title, str) or not title:
        raise LocalValidationError("领域任务缺少题名")
    validated = weekly_activity_domain_contracts.validate_candidate(
        {"domain": domain}
    )
    _store_domain(
        session,
        profile_id=profile_id,
        daily_plan_id=input_row.daily_plan_id,
        content_id=input_row.content_id,
        content_version=input_row.content_version,
        title=title,
        domain=validated["domain"],
        candidate_id=candidate_id,
    )
def _existing_for_source(
    session: Session,
    *,
    profile_id: str,
    daily_plan_id: str,
    content_id: str,
    content_version: int,
    title: str,
) -> tuple[LocalAITask | None, str | None]:
    """An existing task for this exact frozen source, with its domain.

    Any state counts: a cancelled or outcome-unknown request for the very
    same content must never silently start another paid request, and a
    succeeded one already has its result.  Returns the task and, when that
    task succeeded, its candidate domain.
    """
    rows = session.scalars(
        select(LocalAITask)
        .where(
            LocalAITask.profile_id == profile_id,
            LocalAITask.source_kind == SOURCE_KIND,
            LocalAITask.daily_plan_id == daily_plan_id,
            LocalAITask.task_type == TASK_TYPE,
        )
        .order_by(LocalAITask.created_at.desc(), LocalAITask.id.desc())
    ).all()
    for task in rows:
        inp = session.get(LocalAIInput, task.input_id)
        if inp is None or inp.content_id != content_id:
            continue
        if inp.content_version != content_version:
            continue
        if dict(inp.payload_json or {}).get("title") != title:
            continue
        domain = None
        if task.status == "succeeded" and task.current_execution_id is not None:
            candidate = session.scalars(
                select(LocalAICandidate).where(
                    LocalAICandidate.profile_id == profile_id,
                    LocalAICandidate.task_id == task.id,
                    LocalAICandidate.execution_id == task.current_execution_id,
                )
            ).first()
            if candidate is not None:
                try:
                    domain = weekly_activity_domain_contracts.validate_candidate(
                        dict(candidate.raw_candidate_json or {})
                    )["domain"]
                except weekly_activity_domain_contracts.DomainCandidateError:
                    domain = None
        return task, domain
    return None, None
def request_domain(
    session: Session,
    *,
    runtime: Any,
    profile_id: str,
    daily_plan_id: str,
    content_id: str,
    content_version: int,
    title: str,
    objectives: str | None,
    process: str | None,
    grade: str,
    request_id: str,
) -> dict[str, Any]:
    """Return the cached domain, a live task, or start one judgement.

    ``status`` is ``cached`` (no request was needed), ``pending`` (a live
    task already exists for this source) or ``created``.
    """
    with read_scope(session):
        cached = cached_domain(
            session,
            profile_id=profile_id,
            daily_plan_id=daily_plan_id,
            content_id=content_id,
            content_version=content_version,
                title=title,
        )
        if cached is not None:
            return {"status": "cached", "domain": cached, "task_id": None}
        existing, existing_domain = _existing_for_source(
            session,
            profile_id=profile_id,
            daily_plan_id=daily_plan_id,
            content_id=content_id,
            content_version=content_version,
            title=title,
        )
        if existing is not None:
            state = "cached" if existing_domain else "pending"
            return {"status": state, "domain": existing_domain, "task_id": existing.id}
    projected = project_domain_input(
        title=title, objectives=objectives, process=process, grade=grade
    )
    rid = ai_task_service._normalize_request_id(request_id)
    fingerprint = ai_task_service._fingerprint(OP_CREATE, projected)
    if runtime is not None:
        ai_task_service._preflight_ready(runtime, session, TASK_TYPE)
    begin_immediate(session)
    try:
        receipt = ai_task_service._find_receipt(session, profile_id, rid)
        if receipt is not None:
            result = ai_task_service._replay(receipt, OP_CREATE, fingerprint)
            rollback(session)
            return {"status": "pending", "domain": None, "task_id": result.get("task_id")}
        cached = cached_domain(
            session,
            profile_id=profile_id,
            daily_plan_id=daily_plan_id,
            content_id=content_id,
            content_version=content_version,
                title=title,
        )
        if cached is not None:
            rollback(session)
            return {"status": "cached", "domain": cached, "task_id": None}
        existing, existing_domain = _existing_for_source(
            session,
            profile_id=profile_id,
            daily_plan_id=daily_plan_id,
            content_id=content_id,
            content_version=content_version,
            title=title,
        )
        if existing is not None:
            rollback(session)
            state = "cached" if existing_domain else "pending"
            return {"status": state, "domain": existing_domain, "task_id": existing.id}
        now = ai_task_service._now()
        operation_id = new_opaque_id()
        task_id = new_opaque_id()
        input_id = new_opaque_id()
        session.add(
            LocalAITask(
                id=task_id,
                profile_id=profile_id,
                source_kind=SOURCE_KIND,
                source_id=daily_plan_id,
                observation_id=None,
                daily_plan_id=daily_plan_id,
                weekly_plan_id=None,
                listening_record_id=None,
                listening_domain=None,
                listening_group_id=None,
                task_type=TASK_TYPE,
                input_id=input_id,
                status="pending",
                reason=None,
                current_execution_id=None,
                generation=0,
                runtime_meta_json=ai_task_service._meta(ai_task_service.CERTAINTY_NOT_SENT),
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            LocalAIInput(
                id=input_id,
                profile_id=profile_id,
                source_kind=SOURCE_KIND,
                source_id=daily_plan_id,
                observation_id=None,
                source_revision=None,
                daily_plan_id=daily_plan_id,
                content_id=content_id,
                content_version=content_version,
                weekly_plan_id=None,
                weekly_draft_id=None,
                listening_record_id=None,
                listening_domain=None,
                listening_group_id=None,
                create_operation_id=None,
                task_type=TASK_TYPE,
                target_grade=grade,
                input_schema_version=weekly_activity_domain_contracts.INPUT_SCHEMA_VERSION,
                payload_json=projected["payload"],
                dependencies_json=projected["dependencies"],
                dependency_hash=projected["dependency_hash"],
                target_hashes_json=projected["target_hashes"],
                created_at=now,
            )
        )
        ai_task_service._store_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            operation_kind=OP_CREATE,
            fingerprint=fingerprint,
            result={"task_id": task_id, "source_kind": SOURCE_KIND},
        )
        session.commit()
        return {"status": "created", "domain": None, "task_id": task_id}
    except IntegrityError:
        rollback(session)
        with read_scope(session):
            alive = _alive_task(
                session,
                profile_id=profile_id,
                daily_plan_id=daily_plan_id,
                content_id=content_id,
            )
            if alive is not None:
                return {"status": "pending", "domain": None, "task_id": alive.id}
        raise
    except BaseException:
        rollback(session)
        raise


__all__ = [
    "TASK_TYPE",
    "SOURCE_KIND",
    "OP_CREATE",
    "cached_domain",
    "request_domain",
    "project_domain_input",
]
