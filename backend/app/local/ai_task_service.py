"""D2 W3 persistent task service and scheduling state machine.

Engineering spec §2, §4.1, §4.3, §5.2, §10.

Responsibilities:

* task submission with the immutable business-input projection and the
  cross-domain idempotent receipt (``local_ai_operations``); the receipt check
  always runs *before* any version/state check;
* list / detail / cancel / resume / retry;
* the executor-facing state machine: a three-phase claim (decide → load
  material **outside** any DB transaction → re-verify and commit), the
  dispatch mark, bounded retry wait, terminal finalisation, cold-start
  recovery, and credential收口 after every execution end.

Every state change re-checks the full permit (task ↔ execution link,
``permit_id``, ``launch_id``, ``generation``) inside the write transaction and
never trusts a client flag. A retry reuses the *versions pinned by the
existing execution* (including a ``retired`` credential still needed for a
safe retry); a new execution pins the then-current versions. DPAPI / ACL work
never runs inside a write transaction.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ids import new_opaque_id
from app.daily_process_contract import (
    ADAPT_PATCH_SCHEMA,
    ADAPT_PATCH_SCHEMA_V3,
    DailyProcessContractError,
    ExplicitAdaptInstruction,
    adapt_stage_index,
    adapt_step_index,
    explicit_adapt_wire_payload,
    expand_adapt_patch,
    expand_adapt_stage_patch,
    extract_labeled_split_fields,
    merge_split_source_fields,
    normalize_daily_candidate,
    parse_explicit_adapt_instruction,
    raw_has_explicit_key_difficult,
    validate_adapt_change,
    validate_adapt_patch_result,
    validate_explicit_adapt_change,
    validate_inferred_points,
    validate_split_cleanup,
    validate_split_process_boundary,
)
from app.local import ai_inputs, ai_transport
from app.local.base import utc_now
from app.local.errors import (
    LocalAiContractUnsupported,
    LocalAiInputTooLarge,
    LocalAiNotConfigured,
    LocalAiNotFound,
    LocalAiRequestConflict,
    LocalAiRetryAckRequired,
    LocalAiSourceChanged,
    LocalAiTaskActive,
    LocalAiTaskStateConflict,
    LocalProfileRequired,
    LocalStorageError,
    LocalValidationError,
    LocalVersionConflict,
)
from app.local.models import (
    LocalAIState,
    LocalAIAttempt,
    LocalAICandidate,
    LocalAIConfigVersion,
    LocalAICredential,
    LocalAIExecution,
    LocalAIInput,
    LocalAIOperation,
    LocalAITask,
    LocalDailyPlan,
    LocalDailyPlanContent,
    LocalPersonalPromptHead,
    LocalPersonalPromptVersion,
    LocalProfile,
    LocalPromptBundle,
    LocalWeeklyPlan,
    LocalWeeklyPlanContent,
)
from app.local import config_ai_contracts
from app.local import release_profile as release_profiles
from app.local import weekly_activity_domain_contracts
from app.local.prompt_bundles import (
    ADAPT_REVIEW_CONTRACT_VERSION,
    DAILY_REVIEW_CONTRACT_VERSION,
    PACKAGE_CONTRACT_VERSION,
    TASK_TYPES,
    CandidateInvalid,
    canonical_json,
    validate_candidate,
)
from app.local.profile_service import require_context
from app.local.tx import begin_immediate, read_scope, rollback

LIVE_STATUSES = ("pending", "claimed", "dispatching", "retry_wait")
TERMINAL_STATUSES = ("succeeded", "failed", "outcome_unknown", "cancelled")

# Historical tasks/candidates stay readable under v1.  The 2026-12-09 daily
# split/adapt prompts use an independent v2 identity so they can never collide
# with a signed package's contract-1 default revision.
DAILY_REVIEW_TASK_TYPES = frozenset(
    {"daily_lesson_split", "daily_process_adapt"}
)
DAILY_SPLIT_CONTRACT_VERSIONS = (
    PACKAGE_CONTRACT_VERSION,
    DAILY_REVIEW_CONTRACT_VERSION,
)
DAILY_ADAPT_CONTRACT_VERSIONS = (
    PACKAGE_CONTRACT_VERSION,
    DAILY_REVIEW_CONTRACT_VERSION,
    ADAPT_REVIEW_CONTRACT_VERSION,
)
SUPPORTED_CONTRACT_VERSIONS = (PACKAGE_CONTRACT_VERSION,)


def supported_contract_versions(task_type: object) -> tuple[int, ...]:
    """Contract versions this build executes for one task type.

    Split keeps the 2026-12-09 contract-2 identity.  Adapt has its own
    contract-3 identity so the already-signed contract-2 adapt package and its
    historical tasks stay byte-compatible.
    """
    if task_type == "daily_lesson_split":
        return DAILY_SPLIT_CONTRACT_VERSIONS
    if task_type == "daily_process_adapt":
        return DAILY_ADAPT_CONTRACT_VERSIONS
    return SUPPORTED_CONTRACT_VERSIONS


def _supports_task_contract(task_type: object, contract_version: object) -> bool:
    """Daily split/adapt may use v2; every other local task stays on v1.

    Weekly prompt tasks keep their own contract set.  A historical v1 split or
    adapt task/candidate remains executable/readable under v1.
    """
    from app.local import (
        curriculum_ai_contracts,
        directional_revision_contracts,
        weekly_ai_contracts,
    )

    if isinstance(task_type, str) and task_type in curriculum_ai_contracts.TASK_TYPES:
        return (
            type(contract_version) is int
            and contract_version in SUPPORTED_CONTRACT_VERSIONS
        )
    if (
        isinstance(task_type, str)
        and task_type == directional_revision_contracts.TASK_TYPE
    ):
        return (
            type(contract_version) is int
            and contract_version in SUPPORTED_CONTRACT_VERSIONS
        )
    if isinstance(task_type, str) and task_type in weekly_ai_contracts.TASK_TARGETS:
        return weekly_ai_contracts.supports_prompt_contract(
            task_type, contract_version
        )
    from app.local.observation_ai_inputs import OBSERVATION_TASK_TYPES
    from app.local.listening_ai_contracts import TASK_TYPES as LISTENING_TASK_TYPES

    if isinstance(task_type, str) and task_type in TASK_TYPES:
        return (
            type(contract_version) is int
            and contract_version in supported_contract_versions(task_type)
        )
    if isinstance(task_type, str) and (
        task_type in OBSERVATION_TASK_TYPES
        or task_type in LISTENING_TASK_TYPES
        or task_type in config_ai_contracts.TASK_TYPES
        or task_type in weekly_activity_domain_contracts.TASK_TYPES
    ):
        return (
            type(contract_version) is int
            and contract_version in SUPPORTED_CONTRACT_VERSIONS
        )
    return False

OP_CREATE = "ai_task_create"
OP_CANCEL = "ai_task_cancel"
OP_RESUME = "ai_task_resume"
OP_RETRY = "ai_task_retry"

MAX_ATTEMPTS = 2

# A complete provider response that failed strict candidate validation is a
# definite, retryable generation failure: the teacher explicitly asked for one
# automatic retry. Unknown/sent-without-complete-response failures stay out of
# this set and are never re-sent automatically.
_CONFIRMED_RETRYABLE_REASONS = frozenset(
    {
        "candidate_contract_invalid",
        "split_source_mismatch",
        "output_invalid",
        "reasoning_only",
        "output_length",
    }
)
DEFAULT_LIST_LIMIT = 20
MAX_LIST_LIMIT = 100

CERTAINTY_NOT_SENT = "not_sent"
CERTAINTY_RESPONSE = "response_received"
CERTAINTY_UNKNOWN = "unknown"

_CLASSIFIED_FAILURE_TASKS = frozenset({
    "daily_lesson_split",
    "game_observation_generate",
})
_FOUR_COLUMN_TASK = "game_observation_generate"

_INCOMPLETE_TRANSFER_DETAILS = frozenset({
    ai_transport.DETAIL["malformed_frame"],
    ai_transport.DETAIL["incomplete_body"],
    ai_transport.DETAIL["length_mismatch"],
})
_WIRE_FRAMING_DETAILS = frozenset({
    ai_transport.DETAIL["duplicate_header"],
    ai_transport.DETAIL["bad_transfer_encoding"],
    ai_transport.DETAIL["bad_content_encoding"],
    ai_transport.DETAIL["length_conflict"],
    ai_transport.DETAIL["bad_content_length"],
})

# Reasons that mean the task may already have reached the provider.
_SENT_REASONS = frozenset(
    {"provider_error", "timeout_after_dispatch", "rate_limited", "user_stop"}
)

_DEFAULT_WAIT_SECONDS = (5, 30)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _now() -> datetime:
    return utc_now()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _normalize_request_id(value: object) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise LocalValidationError("request_id 必须是 UUID")


def _meta(
    certainty: str,
    *,
    user_stop: bool = False,
    permit_revoked_at: datetime | None = None,
    next_attempt_at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "processing_certainty": certainty,
        "user_stop_requested": bool(user_stop),
        "permit_revoked_at": _iso(permit_revoked_at),
        "next_attempt_at": _iso(next_attempt_at),
    }


def _profile_id(session: Session) -> str:
    row = session.scalars(select(LocalProfile)).first()
    if row is None:
        raise LocalProfileRequired()
    return row.id


WEEKLY_TARGETS = {
    "weekly_games_select": "games",
    "weekly_key_week_focus": "key_week_focus",
    "weekly_environment_setup": "environment_setup",
    "weekly_habit_culture": "habit_culture",
    "weekly_home_cooperation": "home_cooperation",
    "weekly_materials_generate": "materials",
}

# Fixed per-column item counts for the four weekly text columns (2026-11-30
# teacher decision).  These live in ``instructions`` — the hard constraints —
# not in the signed bundle's guidance, so an enabled official v13 package whose
# older column guidance says "数量按实际" cannot override the teacher's current
# requirement.  A column task's whole payload is the single ``text`` string, so
# the count is expressed as numbered real lines.
WEEKLY_COLUMN_ITEM_COUNTS = {
    "weekly_key_week_focus": 3,
    "weekly_environment_setup": 3,
    "weekly_habit_culture": 3,
    "weekly_home_cooperation": 1,
}


def _weekly_column_rule(task_type: str) -> str:
    """Hard count/numbering rule for one weekly column task."""
    count = WEEKLY_COLUMN_ITEM_COUNTS[task_type]
    if count == 1:
        return (
            "本栏目固定只写 1 句：用 1 句完整、可直接使用的话表达，不加任何编号、"
            "标题、称呼或前缀；含标点合计不超过 28 字，用自然、简洁的完整句子表达，"
            "不要为凑字数删掉关键语意；不要拆成多条，也不要添加与家园共育无关的补充条目。"
        )
    return (
        f"本栏目固定写且只写 {count} 条：恰好 {count} 条独立、不重复、可分别执行的内容，"
        "每条各占一行，依次以“1. ”、“2. ”、“3. ”阿拉伯数字编号；不得多写或少写，"
        "不得合并成一段，不得用子项、空行或补充说明凑数。"
        "实际写入每行含序号和标点合计不超过 40 字；内容多时自然精简为完整短句，保留完整可执行的语意，不要截断句子。"
    )


# A leading item number is only "1. "/"2. "/"3. " with a real separator after
# the digit.  "1.5米" or "3.5岁" has no separator, so it is never counted as an
# item marker (and is never re-numbered).
_COLUMN_ITEM_LINE = re.compile(r"^\s*([0-9]{1,2})\s*[.．、)）]\s*\S")


def _column_item_count(text: str) -> int:
    """Count the numbered items in a generated column body.

    Only leading "N." markers are counted.  A body without any marker is a
    single item.  Content such as "1.5米" is not a marker and cannot inflate
    or deflate the count.
    """
    lines = [line for line in text.replace("\r\n", "\n").split("\n") if line.strip()]
    marked = [line for line in lines if _COLUMN_ITEM_LINE.match(line)]
    if not marked:
        return 1 if lines else 0
    return len(marked)


def _assert_weekly_column_count(task_type: str, validated: dict) -> None:
    """Refuse a new model column whose item count is not the fixed requirement.

    This is a *generation* boundary only: it runs on freshly returned model
    output, so a wrong count becomes a handled failure the teacher can retry,
    never a silently trimmed or padded candidate.  Adopted, teacher-edited,
    historical and restored column text is never checked or rewritten.
    """
    expected = WEEKLY_COLUMN_ITEM_COUNTS.get(task_type)
    if expected is None:
        return
    text = validated.get("text") if isinstance(validated, dict) else None
    if not isinstance(text, str):
        return
    actual = _column_item_count(text)
    if actual != expected:
        raise CandidateInvalid(
            f"栏目条数不符（要求 {expected} 条，生成 {actual} 条），请重新生成"
        )


WEEKLY_COLUMN_MAX_ITEM_CHARS = 40
MATERIAL_ITEM_MAX_CHARS = 35
_COLUMN_ITEM_PREFIX = re.compile(r"^\s*[0-9]{1,2}\s*[.．、)）]\s*(\S.*)$")
_MATERIAL_GROUP_PREFIX = re.compile(r"^[^：:\n]{1,10}[：:](.+)$")
_MATERIAL_KIND_SPLIT = re.compile(r"[、,，;；/]")
_HOME_HEADING = re.compile(
    r"^\s*(?:(?:[0-9]{1,2}\s*[.．、)）]|[-*•])\s*)?"
    r"(?:(?:本周)?(?:家园共育(?:小任务)?|家园合作|家庭小任务|家长配合)|温馨提示|建议)"
    r"(?:\s*[:：]\s*|\s+)"
)
_HOME_GREETING = re.compile(
    r"^\s*(?:各位家长|家长朋友们|亲爱的家长|家长们)\s*(?:[:：,，]\s*|\s+)"
)
_HOME_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;])\s*")
_HOME_CONNECTOR = re.compile(r"^(?:并|同时|另外|此外|还要|再)")
HOME_COOPERATION_TARGET_MIN = 20
HOME_COOPERATION_TARGET_MAX = 28
HOME_COOPERATION_MAX_CHARS = 28


def _compact_weekly_text(value: str) -> str:
    """Remove only presentation whitespace/punctuation noise.

    The teacher's requirement is a character budget, but silently cutting a
    sentence would lose meaning.  This helper compacts what is safe to compact
    (spaces, repeated punctuation) and never drops content words.
    """
    text = value.strip()
    text = re.sub(r"[ \t\u3000]+", " ", text)
    # Spaces inside Chinese prose are presentation noise; removing them never
    # changes the words and helps meet the teacher's character budget.
    text = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"\s*([，。；：、！？,.!?;:])\s*", r"\1", text)
    text = re.sub(r"([，。；、！？])\1+", r"\1", text)
    return text.strip()


def _finish_weekly_home_output(text: str) -> str:
    """Keep one complete, short home-cooperation task from a verbose answer.

    Old personal guidance may ask for several paragraphs or aspects.  The
    current teacher decision is one most-relevant family task in one short
    sentence (about 20–28 characters, hard-capped at 28 including punctuation),
    with no heading, greeting, numbering or prefix.  If the model returns
    several complete short sentences, select one whole sentence; never cut a
    sentence in half or combine fragments into a new claim.
    """
    raw = text.replace("\r\n", "\n").replace("\r", "\n")
    candidates: list[str] = []
    for paragraph in raw.split("\n"):
        line = paragraph.strip()
        if not line:
            continue
        line = re.sub(r"^\s*#+\s*", "", line)
        line = line.replace("**", "").strip()
        line = re.sub(r"^\s*(?:[0-9]{1,2}\s*[.．、)）]|[-*•])\s*", "", line)
        line = _HOME_HEADING.sub("", line, count=1).strip()
        line = _HOME_GREETING.sub("", line, count=1).strip()
        if not line or re.fullmatch(
            r"(?:本周)?(?:家园共育(?:小任务)?|家园合作|家庭小任务|家长配合|温馨提示|建议)",
            line,
        ):
            continue
        for sentence in _HOME_SENTENCE_SPLIT.split(line):
            sentence = _compact_weekly_text(sentence)
            if not sentence or _HOME_CONNECTOR.match(sentence):
                continue
            if len(sentence) > HOME_COOPERATION_MAX_CHARS:
                continue
            candidates.append(sentence)
    if not candidates:
        raise CandidateInvalid(
            "家园共育只写 1 句约20–28字的家庭小任务短句（含标点不超过 28 字）；"
            "不要标题、称呼、分点、多段或前缀，请重新生成"
        )
    preferred = [
        sentence
        for sentence in candidates
        if HOME_COOPERATION_TARGET_MIN <= len(sentence) <= HOME_COOPERATION_TARGET_MAX
    ]
    if preferred:
        return preferred[0]
    # A single complete sentence shorter than the preferred band is still more
    # useful than failing; the hard 28-character limit above is unchanged.
    return candidates[0]


def _finish_weekly_column_output(task_type: str, text: str) -> str:
    """Normalize safe whitespace and enforce the 40-character item budget.

    A fresh model column is compacted first; only if a real sentence still
    exceeds the budget is the candidate rejected so the existing automatic
    retry can ask the model for a natural short version.  Stored/adopted
    historical text never passes through this function.
    """
    if not isinstance(text, str):
        return text
    if task_type == "weekly_home_cooperation":
        return _finish_weekly_home_output(text)
    lines = [
        line.strip()
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]
    expected = WEEKLY_COLUMN_ITEM_COUNTS.get(task_type)
    numbered = any(_COLUMN_ITEM_PREFIX.match(line) for line in lines)
    if expected == 1 and not numbered:
        result = _compact_weekly_text("".join(lines))
        if len(result) > WEEKLY_COLUMN_MAX_ITEM_CHARS:
            raise CandidateInvalid(
                f"栏目正文含标点共 {len(result)} 字，超过 "
                f"{WEEKLY_COLUMN_MAX_ITEM_CHARS} 字；请自然精简后重新生成"
            )
        return result
    normalized: list[str] = []
    for line in lines:
        marked = _COLUMN_ITEM_PREFIX.match(line)
        if marked is not None:
            prefix = line[: marked.start(1)].strip()
            normalized.append(f"{prefix} {_compact_weekly_text(marked.group(1))}")
        else:
            normalized.append(_compact_weekly_text(line))
    result = "\n".join(normalized)
    _assert_weekly_column_count(task_type, {"text": result})
    for index, line in enumerate(result.split("\n"), start=1):
        if len(line) > WEEKLY_COLUMN_MAX_ITEM_CHARS:
            raise CandidateInvalid(
                f"栏目第 {index} 行含序号和标点共 {len(line)} 字，超过 "
                f"{WEEKLY_COLUMN_MAX_ITEM_CHARS} 字；请自然精简后重新生成"
            )
    return result


def _finish_weekly_materials_output(validated: dict) -> dict:
    """Enforce one area row, 3–5 distinct kinds, <=35 characters.

    A real model may return one area line, several single-material items, or
    the same area split over multiple lines.  This function never invents an
    area or splits one area into several; a loose set of single materials with
    no area label is treated as one group.  Suggested duplicates are removed
    without adding anything; extracted evidence is never rewritten, so an
    invalid extracted shape is rejected for the ordinary retry.
    """
    items = validated.get("items") if isinstance(validated, dict) else None
    if not isinstance(items, list):
        return validated

    def kinds_of(text: str) -> list[str]:
        # Treat 及/和/与 between material names as list joins; a bare
        # "纸及水" is two materials, while a single word remains one.
        text = re.sub(
            r"(?<=[\u4e00-\u9fff])(?:及|和|与)(?=[\u4e00-\u9fff])",
            "、",
            text,
        )
        parts = _MATERIAL_KIND_SPLIT.split(text)
        return [part.strip() for part in parts if part.strip()]

    def unique_kinds(kinds: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for kind in kinds:
            if kind in seen:
                continue
            seen.add(kind)
            result.append(kind)
        return result

    def split_area(text: str) -> tuple[str, list[str]] | None:
        match = _MATERIAL_GROUP_PREFIX.match(text)
        if match is None:
            return None
        area = text[: match.start(1)].rstrip("：:").strip()
        return area, kinds_of(match.group(1))

    def validate_area_line(
        text: str,
        index: int,
        *,
        allow_dedupe: bool,
    ) -> tuple[str, list[str]]:
        if "\n" in text or "\r" in text:
            raise CandidateInvalid(
                f"材料第 {index} 项必须是一行；请按区域归并后重新生成"
            )
        if len(text) > MATERIAL_ITEM_MAX_CHARS:
            raise CandidateInvalid(
                f"材料第 {index} 项含标点共 {len(text)} 字，超过 "
                f"{MATERIAL_ITEM_MAX_CHARS} 字；请按区域自然精简后重新生成"
            )
        parsed = split_area(text)
        if parsed is None:
            raise CandidateInvalid(
                f"材料第 {index} 项没有区域名称；请按区域归并后重新生成"
            )
        area, kinds = parsed
        distinct = unique_kinds(kinds)
        if len(distinct) != len(kinds):
            if not allow_dedupe:
                raise CandidateInvalid(
                    f"材料第 {index} 项含重复材料，抽取原文不能改写；请重新生成"
                )
            if not 3 <= len(distinct) <= 5:
                raise CandidateInvalid(
                    f"材料第 {index} 项去重后不足 3 种材料；请重新生成"
                )
            text = f"{area}：{'、'.join(distinct)}"
            if len(text) > MATERIAL_ITEM_MAX_CHARS:
                raise CandidateInvalid(
                    f"材料第 {index} 项去重后仍超过 {MATERIAL_ITEM_MAX_CHARS} 字；"
                    "请重新生成"
                )
            kinds = distinct
        if not 3 <= len(kinds) <= 5:
            raise CandidateInvalid(
                f"材料第 {index} 项应按区域列出 3–5 种不同材料，当前 "
                f"{len(kinds)} 种；请自然归并后重新生成"
            )
        return text, kinds

    normalized: list[dict] = []
    areas: dict[str, int] = {}
    area_meta: dict[str, dict] = {}
    loose: list[str] = []
    saw_area = False

    def add_area(
        text: str,
        area: str,
        item: dict,
        *,
        allow_dedupe: bool,
    ) -> None:
        nonlocal saw_area
        if area in areas:
            raise CandidateInvalid(
                f"材料区域“{area}”被拆成了多行；每个区域只能有一行 3–5 种材料，"
                "请按区域合并后重新生成"
            )
        checked, kinds = validate_area_line(
            text, len(normalized) + 1, allow_dedupe=allow_dedupe
        )
        areas[area] = len(normalized) + 1
        area_meta[area] = {"index": len(normalized), "kinds": kinds}
        saw_area = True
        normalized.append({**item, "text": checked})

    for item in items:
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        text = item.get("text")
        if not isinstance(text, str):
            normalized.append(item)
            continue
        origin = item.get("origin")
        parts = [
            part.strip()
            for part in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if part.strip()
        ]
        if not parts:
            normalized.append(item)
            continue
        if origin == "extracted":
            if len(parts) != 1:
                raise CandidateInvalid(
                    "抽取材料必须保留原文单行；不能拆分或改写抽取证据，请重新生成"
                )
            parsed = split_area(parts[0])
            if parsed is None:
                raise CandidateInvalid(
                    "抽取材料缺少区域名称或不是 3–5 种区域列表；"
                    "不能改写引用，请重新生成"
                )
            area, kinds = parsed
            add_area(parts[0], area, item, allow_dedupe=False)
            continue
        if (
            len(parts) > 1
            and split_area(parts[0]) is not None
            and all(split_area(part) is None for part in parts[1:])
        ):
            # A wrapped continuation belongs to the same area line, not to a
            # second fake area.  Join it before the 3–5-kind check.
            combined = parts[0]
            for part in parts[1:]:
                if combined.endswith(("、", ",", "，", ";", "；", "/")):
                    combined += part
                else:
                    combined += f"、{part}"
            parts = [combined]
        for part in parts:
            parsed = split_area(part)
            if parsed is None:
                loose.extend(kinds_of(_compact_weekly_text(part)))
                continue
            area, kinds = parsed
            compact = _compact_weekly_text(part)
            checked, _kinds = validate_area_line(
                compact, len(normalized) + len(loose) + 1, allow_dedupe=True
            )
            add_area(checked, area, item, allow_dedupe=True)

    if loose:
        if saw_area:
            if len(areas) == 1:
                area = next(iter(areas))
                meta = area_meta[area]
                existing_item = normalized[meta["index"]]
                if existing_item.get("origin") != "extracted":
                    distinct = unique_kinds([*meta["kinds"], *loose])
                    if not 3 <= len(distinct) <= 5:
                        raise CandidateInvalid(
                            f"材料区域“{area}”合并未标区材料后应按区域列出 "
                            f"3–5 种不同材料，当前 {len(distinct)} 种；"
                            "请按区域归并后重新生成"
                        )
                    merged_text = f"{area}：{'、'.join(distinct)}"
                    if len(merged_text) > MATERIAL_ITEM_MAX_CHARS:
                        raise CandidateInvalid(
                            f"材料区域“{area}”合并后含标点共 {len(merged_text)} 字，"
                            f"超过 {MATERIAL_ITEM_MAX_CHARS} 字；请自然精简后重新生成"
                        )
                    normalized[meta["index"]] = {
                        **existing_item,
                        "text": merged_text,
                    }
                    loose = []
                else:
                    raise CandidateInvalid(
                        "抽取材料不能与未标明区域的零散材料混用或改写；"
                        "请按原区域整理后重新生成"
                    )
            if loose:
                raise CandidateInvalid(
                    "材料同时出现带区域名称的行和未标明区域的零散材料；"
                    "请统一按区域标明或只输出一组无分区材料后重新生成"
                )
        else:
            distinct = unique_kinds(loose)
            if not 3 <= len(distinct) <= 5:
                raise CandidateInvalid(
                    f"无分区材料应合并为一组 3–5 种不同材料，当前 {len(distinct)} 种；"
                    "请重新生成"
                )
            text = "、".join(distinct)
            if len(text) > MATERIAL_ITEM_MAX_CHARS:
                raise CandidateInvalid(
                    f"无分区材料合计 {len(text)} 字，超过 {MATERIAL_ITEM_MAX_CHARS} 字；"
                    "请自然精简后重新生成"
                )
            normalized.append(
                {"text": text, "origin": "suggested", "evidence_refs": []}
            )

    validated["items"] = normalized
    return validated


def _free_choice_point_keys(points: list[str]) -> list[str]:
    from app.local import weekly_plan_content

    return [weekly_plan_content._objective_point_key(point) for point in points]


def _format_free_choice_points(points: list[str]) -> str:
    return "\n".join(
        f"{index}. {point}" for index, point in enumerate(points, start=1)
    )


def _normalize_free_choice_objective(value: object) -> str:
    """Validate and format one fresh three-point self-choice objective."""
    if not isinstance(value, str):
        raise CandidateInvalid("自选游戏目标必须是字符串")
    from app.local import weekly_plan_content

    points = weekly_plan_content.parse_free_choice_objective_points(value)
    keys = _free_choice_point_keys(points)
    if len(points) != 3 or len(set(keys)) != 3:
        raise CandidateInvalid(
            "自选游戏目标需写明 3 点简短、互异且与游戏名称相关的目标；"
            "每点单独一行并用“1. ”“2. ”“3. ”编号，请重新生成"
        )
    return _format_free_choice_points(points)


def _assert_weekly_game_objectives(validated: dict) -> None:
    """A freshly generated self-choice slot must carry a real objective.

    Daily source groups may legitimately have an empty shared objective in old
    archives.  The model must then choose another source or an AI supplement
    with a generated objective; copying the empty value is never accepted.  A
    freshly generated AI supplement must have three short distinct points.
    Stored historical candidates remain readable because this check runs only
    on fresh model output.
    """
    slots = validated.get("outdoor_game_slots") if isinstance(validated, dict) else None
    if not isinstance(slots, dict):
        return
    slot = slots.get("free_choice_1")
    if slot is None:
        return
    objectives = slot.get("shared_objectives") if isinstance(slot, dict) else None
    if not isinstance(objectives, str) or not objectives.strip():
        raise CandidateInvalid("自选游戏缺少非空目标，请重新生成")
    if isinstance(slot, dict) and slot.get("source_kind") != "daily_plan":
        from app.local import weekly_plan_content

        points = weekly_plan_content.parse_free_choice_objective_points(objectives)
        keys = _free_choice_point_keys(points)
        if len(points) != 3 or len(set(keys)) != 3:
            raise CandidateInvalid(
                "自选游戏目标需写明 3 点简短、互异且与游戏名称相关的目标；"
                "每点单独一行并用“1. ”“2. ”“3. ”编号，请重新生成"
            )


def _assert_weekly_scoped_free_choice(
    validated: dict,
    game_scope: object,
    existing_name: str | None = None,
    existing_objective: str | None = None,
) -> None:
    from app.local import weekly_plan_content

    if game_scope != "free_choice_1":
        _assert_weekly_game_objectives(validated)
        if game_scope is None:
            slots = (
                validated.get("outdoor_game_slots")
                if isinstance(validated, dict)
                else None
            )
            slot = slots.get("free_choice_1") if isinstance(slots, dict) else None
            if isinstance(slot, dict) and slot.get("source_kind") != "daily_plan":
                slot["shared_objectives"] = _normalize_free_choice_objective(
                    slot.get("shared_objectives")
                )
        return
    slots = validated.get("outdoor_game_slots") if isinstance(validated, dict) else None
    slot = slots.get("free_choice_1") if isinstance(slots, dict) else None
    if slot is None:
        raise CandidateInvalid("本次未生成自选游戏，请重新生成")
    if not isinstance(slot, dict):
        raise CandidateInvalid("自选游戏缺少非空目标，请重新生成")
    if existing_name:
        name = slot.get("name")
        if not isinstance(name, str) or name.strip() != existing_name.strip():
            raise CandidateInvalid(
                "本次只为已有自选游戏补目标，生成的游戏名称与现有名称不一致；"
                "请保留原名称后重新生成"
            )
    objective = slot.get("shared_objectives")
    if not isinstance(objective, str) or not objective.strip():
        raise CandidateInvalid("自选游戏缺少非空目标，请重新生成")
    existing_points = (
        weekly_plan_content.parse_free_choice_objective_points(existing_objective)
        if isinstance(existing_objective, str)
        else []
    )
    if existing_points and len(existing_points) >= 3:
        # Three existing points are never overwritten by a targeted request.
        # A daily source candidate must stay byte-identical to its manifest
        # handle; the adoption merge itself also preserves the existing slot.
        if slot.get("source_kind") != "daily_plan":
            slot["shared_objectives"] = existing_objective.strip()
        return
    candidate_points = weekly_plan_content.parse_free_choice_objective_points(objective)
    candidate_keys = _free_choice_point_keys(candidate_points)
    if existing_points:
        merged_text = weekly_plan_content.merge_free_choice_objective_text(
            existing_objective, objective
        )
        merged_points = weekly_plan_content.parse_free_choice_objective_points(
            merged_text
        )
        merged_keys = _free_choice_point_keys(merged_points)
        preserved_prefix = merged_text.startswith(existing_objective.strip())
        if (
            len(merged_points) != 3
            or len(set(merged_keys)) != 3
            or not preserved_prefix
        ):
            raise CandidateInvalid(
                "定向补足自选游戏目标需逐字保留已有目标原文并补足为 3 点简短互异目标；"
                "请重新生成"
            )
        if slot.get("source_kind") != "daily_plan":
            slot["shared_objectives"] = merged_text
        else:
            # A daily-plan source text is bound to the manifest handle and
            # cannot be rewritten in the candidate; the adoption merge still
            # produces the supplemented three-point objective.
            if objective.strip() != merged_text.strip():
                source_merged = weekly_plan_content.parse_free_choice_objective_points(
                    objective
                )
                source_keys = _free_choice_point_keys(source_merged)
                if (
                    len(source_merged) != 3
                    or len(set(source_keys)) != 3
                    or not all(
                        key in source_keys
                        for key in _free_choice_point_keys(existing_points)
                    )
                ):
                    raise CandidateInvalid(
                        "日来源自选游戏需保留已有目标并输出 3 点简短互异目标；"
                        "请改用 ai_supplement 补足后重新生成"
                    )
        return
    if slot.get("source_kind") != "daily_plan":
        slot["shared_objectives"] = _normalize_free_choice_objective(objective)
        return
    # A daily source slot cannot be rewritten; accept it only when it already
    # carries three distinct points for a targeted free-choice repair.
    if existing_name:
        if len(candidate_points) != 3 or len(set(candidate_keys)) != 3:
            raise CandidateInvalid(
                "自选游戏目标需写明 3 点简短、互异且与游戏名称相关的目标；"
                "请改用 ai_supplement 补足后重新生成"
            )


def require_task(
    session: Session,
    task_id: str,
    *,
    source_kind: str = "daily_plan",
    weekly_plan_id: str | None = None,
    source_id: str | None = None,
) -> LocalAITask:
    task = session.get(LocalAITask, task_id, populate_existing=True)
    if task is None or task.source_kind != source_kind:
        raise LocalAiNotFound("未找到该 AI 任务")
    if source_kind == "weekly_plan" and task.weekly_plan_id != weekly_plan_id:
        raise LocalAiNotFound("未找到该 AI 任务")
    if source_kind == "one_to_one_listening" and (
        source_id is None or task.listening_record_id != source_id
    ):
        raise LocalAiNotFound("未找到该 AI 任务")
    if source_kind == "curriculum_deliberation" and (
        source_id is None or task.source_id != source_id
    ):
        raise LocalAiNotFound("未找到该 AI 任务")
    return task


def _attempt_no(session: Session, execution_id: str) -> int:
    return int(
        session.scalar(
            select(func.max(LocalAIAttempt.attempt_no)).where(
                LocalAIAttempt.execution_id == execution_id
            )
        )
        or 0
    )


def _certainty(task: LocalAITask) -> str:
    return (task.runtime_meta_json or {}).get("processing_certainty") or CERTAINTY_NOT_SENT


def _cleanup_credentials(session: Session, profile_id: str, now: datetime) -> None:
    """Clear credentials no longer pinned by a live execution/task.

    The pending execution/task changes must be visible to the retained-set
    query first (the session has ``autoflush=False``), otherwise a just-ended
    execution still looks live and keeps its old key material.
    """
    from app.local.ai_config_service import _clear_replaced_credentials

    session.flush()
    state = session.get(LocalAIState, profile_id)
    keep_id = None
    if state is not None and state.current_config_version is not None:
        config = session.get(
            LocalAIConfigVersion, (profile_id, state.current_config_version)
        )
        keep_id = config.credential_id if config is not None else None
    _clear_replaced_credentials(session, profile_id, keep_id, now)


# ---------------------------------------------------------------------------
# Receipts (cross-domain idempotency)
# ---------------------------------------------------------------------------


def _find_receipt(session: Session, profile_id: str, request_id: str):
    return session.scalars(
        select(LocalAIOperation).where(
            LocalAIOperation.profile_id == profile_id,
            LocalAIOperation.request_id == request_id,
        )
    ).first()


def _fingerprint(operation_kind: str, payload: dict[str, Any]) -> str:
    return _digest({"operation_kind": operation_kind, "payload": payload})


def _replay(
    receipt: LocalAIOperation, operation_kind: str, fingerprint: str
) -> dict[str, Any]:
    if receipt.operation_kind != operation_kind or receipt.request_fingerprint != fingerprint:
        raise LocalAiRequestConflict(
            "同一请求 ID 已用于不同操作或不同内容，不得自动换键"
        )
    return dict(receipt.result_json or {})


def _store_receipt(
    session: Session,
    *,
    profile_id: str,
    request_id: str,
    operation_kind: str,
    fingerprint: str,
    result: dict[str, Any],
) -> None:
    session.add(
        LocalAIOperation(
            id=new_opaque_id(),
            profile_id=profile_id,
            request_id=request_id,
            operation_kind=operation_kind,
            request_fingerprint=fingerprint,
            fingerprint_kind="sha256",
            fingerprint_key_id=None,
            result_json=result,
            created_at=_now(),
        )
    )


def peek_operation(
    session: Session,
    *,
    request_id: object,
    operation_kind: str,
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    """Return a committed receipt's result, or None when no receipt exists.

    Used by the API so a same-key committed operation is read back *before*
    any executor-availability check; a same-key/different-body request still
    raises ``AI_REQUEST_CONFLICT``.
    """
    rid = _normalize_request_id(request_id)
    fingerprint = _fingerprint(operation_kind, payload)
    with read_scope(session):
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
        if receipt is None:
            return None
        return _replay(receipt, operation_kind, fingerprint)


def _normalize_optional_text(
    value: object, field: str, max_length: int
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise LocalValidationError(f"{field} 必须是字符串")
    text = value.strip()
    if text == "":
        return None
    if len(text) > max_length:
        raise LocalValidationError(f"{field} 超过长度上限")
    return text


def require_adapt_baseline(payload: dict[str, Any]) -> str:
    value = payload.get("split_baseline_process")
    if not isinstance(value, str) or not value.strip():
        raise LocalValidationError(
            "缺少已保存的拆分基准：请先完成教案拆分并保存，再进行适龄调整"
        )
    return value


def _preflight_size(
    runtime: Any,
    session: Session,
    task_type: str,
    target_grade: object,
    plan_id: str,
    holiday_provider: ai_inputs.HolidayProvider | None,
    base_candidate_id: str | None = None,
    revision_instruction: str | None = None,
    implementation_materials: str | None = None,
    target_section: str | None = None,
    source_candidate_id: str | None = None,
    include_adapt_activity: bool = True,
    include_split_boundary: int = 0,
    include_adapt_source: int = 0,
) -> None:
    """Refuse an over-limit *serialized* request before creating anything.

    Runs outside the write transaction; the authoritative re-check happens at
    claim time against the pinned versions.  Both protocol flags come from the
    caller: a new task derives them from the current prompt, while resume/retry
    reuses the input row's frozen markers.
    """
    from app.local.ai_config_service import _read_config

    with read_scope(session):
        plan, content = _load_plan_and_content(session, plan_id)
        projected = ai_inputs.project_input(
            session,
            plan=plan,
            content=content,
            task_type=task_type,
            target_grade=target_grade,
            holiday_provider=holiday_provider,
            base_candidate_id=base_candidate_id,
            revision_instruction=revision_instruction,
            implementation_materials=implementation_materials,
            target_section=target_section,
            source_candidate_id=source_candidate_id,
            include_adapt_activity=include_adapt_activity,
            include_split_boundary=include_split_boundary,
            include_adapt_source=include_adapt_source,
        )
        if task_type == "daily_process_adapt":
            require_adapt_baseline(projected.payload)
        state, config, _credential = _read_config(session)
        model = config.model if config is not None else ""
        head, version = _current_prompt(session, state.profile_id if state else "", task_type)
        bundle = None
        guidance: dict[str, Any] = {}
        output_schema: dict[str, Any] = {}
        if version is not None:
            guidance = dict(version.guidance_json or {})
            bundle = session.get(
                LocalPromptBundle,
                (task_type, version.contract_version, version.based_default_revision),
            )
        if bundle is not None:
            output_schema = dict(bundle.output_schema_json or {})
    size = serialized_request_bytes(
        task_type=task_type,
        contract_version=version.contract_version if version else 1,
        output_schema=output_schema,
        guidance=guidance,
        payload=projected.payload,
        model=model or "",
        split_boundary=include_split_boundary,
        adapt_source=include_adapt_source,
    )
    if size > ai_transport.REQUEST_MAX_BYTES:
        raise LocalAiInputTooLarge(
            details={
                "serialized_bytes": size,
                "limit": ai_transport.REQUEST_MAX_BYTES,
            }
        )


def _preflight_ready(runtime: Any, session: Session, task_type: str) -> None:
    """Advisory AI readiness before the write transaction.

    The authoritative re-check happens at claim time. DPAPI/ACL work runs here,
    outside any write transaction, so a slow credential read never holds a
    content write lock.
    """
    from app.local.errors import LocalCredentialUnavailable, LocalPromptSyncUnavailable
    from app.local.ai_config_service import _build_store, _decrypt_secret, _read_config

    error = getattr(runtime, "prompt_sync_error", None)
    if error:
        raise LocalPromptSyncUnavailable(details={"reason": error})
    with read_scope(session):
        _require_ai_ready(session, task_type)
        state, config, credential = _read_config(session)
        if state is None:
            raise LocalProfileRequired()
        if config is None or config.credential_id is None:
            raise LocalAiNotConfigured()
        profile_id = state.profile_id
        database_uuid = state.database_uuid
        credential_id = config.credential_id
        credential_root = getattr(runtime, "credential_root", None)
    store = _build_store(profile_id, database_uuid, credential_root)
    secret = _decrypt_secret(credential, store, profile_id, credential_id)
    if secret is None:
        raise LocalCredentialUnavailable()


# ---------------------------------------------------------------------------
# Output projection
# ---------------------------------------------------------------------------


def _allowed_actions(task: LocalAITask) -> list[str]:
    status = task.status
    certainty = _certainty(task)
    if status in ("pending", "claimed", "dispatching", "retry_wait"):
        return ["cancel"]
    if status == "succeeded":
        return ["view"]
    if status == "cancelled":
        return ["view"]
    if status in ("failed", "outcome_unknown"):
        return ["retry", "view"]
    if status == "paused":
        actions: list[str] = []
        if task.reason != "source_changed":
            if certainty == CERTAINTY_NOT_SENT:
                actions.append("resume")
            actions.append("retry")
        actions.extend(["cancel", "view"])
        return actions
    return ["view"]


def task_out(session: Session, task: LocalAITask) -> dict[str, Any]:
    inp = session.get(LocalAIInput, task.input_id)
    meta = dict(task.runtime_meta_json or {})
    certainty = _certainty(task)
    execution_out = None
    candidate_id = None
    if task.current_execution_id:
        execution = session.get(LocalAIExecution, task.current_execution_id)
        if execution is not None:
            execution_out = {
                "id": execution.id,
                "generation": execution.generation,
                "ai_config_version": execution.config_version,
                "personal_revision": execution.personal_revision,
                "contract_version": execution.contract_version,
                "default_revision": execution.default_revision,
                "attempt_no": _attempt_no(session, execution.id) or None,
            }
            try:
                candidate = session.scalars(
                    select(LocalAICandidate).where(
                        LocalAICandidate.execution_id == execution.id
                    )
                ).first()
            except ValueError:
                raise LocalStorageError("候选内容损坏") from None
            candidate_id = candidate.id if candidate is not None else None
    input_summary: dict[str, Any] = {
        "content_version": inp.content_version if inp else None,
        "target_grade": inp.target_grade if inp else None,
        "dependency_hash": inp.dependency_hash if inp else None,
        "source_revision": inp.source_revision if inp else None,
    }
    if inp is not None:
        deps = dict(inp.dependencies_json or {})
        target_section = deps.get("target_section")
        if target_section is not None:
            input_summary["target_section"] = target_section
        if inp.task_type == "daily_process_adapt" and deps.get("source_split_candidate_id"):
            input_summary["source_split_candidate_id"] = deps.get(
                "source_split_candidate_id"
            )
            input_summary["source_split_content_version"] = deps.get(
                "source_split_content_version"
            )
            input_summary["source_split_target_grade"] = deps.get(
                "source_split_target_grade"
            )
        warning = ai_inputs.calendar_coverage_warning(inp.dependencies_json or {})
        if warning is not None:
            input_summary["calendar_coverage_warning"] = warning
        if inp.source_kind == "game_observation":
            deps = dict(inp.dependencies_json or {})
            internal = dict(deps.get("internal") or {})
            input_summary["input_schema_version"] = inp.input_schema_version
            input_summary["wire_schema_version"] = internal.get("wire_schema_version")
            input_summary["missing_fields"] = list(internal.get("missing_fields") or [])
            input_summary["warnings"] = list(internal.get("warnings") or [])
    result = {
        "id": task.id,
        "plan_id": task.daily_plan_id,
        "task_type": task.task_type,
        "status": task.status,
        "reason": task.reason,
        "processing_certainty": certainty,
        "user_stop_requested": bool(meta.get("user_stop_requested")),
        "created_at": _iso(task.created_at),
        "updated_at": _iso(task.updated_at),
        "input_summary": input_summary,
        "execution": execution_out,
        "candidate_id": candidate_id,
        "allowed_actions": _allowed_actions(task),
        "retry_requires_ack": certainty == CERTAINTY_UNKNOWN,
    }
    if task.source_kind == "game_observation":
        result["source_kind"] = task.source_kind
        result["observation_id"] = task.observation_id
    if task.source_kind == "curriculum_deliberation":
        result["source_kind"] = task.source_kind
        result["record_id"] = task.source_id
    if task.source_kind == "one_to_one_listening":
        result.pop("plan_id", None)
        inp = session.get(LocalAIInput, task.input_id)
        result.update(
            {
                "task_id": task.id,
                "source_kind": "one_to_one_listening",
                "source_id": task.source_id,
                "listening_record_id": task.listening_record_id,
                "listening_domain": task.listening_domain,
                "listening_group_id": task.listening_group_id,
                "input_summary": {
                    "source_revision": inp.source_revision if inp is not None else None,
                    "dependency_hash": inp.dependency_hash if inp is not None else None,
                    "target_hashes": dict(inp.target_hashes_json or {}) if inp is not None else {},
                    "create_operation_id": inp.create_operation_id if inp is not None else None,
                },
            }
        )
        result.pop("id", None)
    if task.source_kind == "weekly_plan":
        result.pop("plan_id", None)
        content = (
            session.get(LocalWeeklyPlanContent, inp.weekly_draft_id)
            if inp is not None
            else None
        )
        deps = dict(inp.dependencies_json or {}) if inp is not None else {}
        result.update(
            {
                "task_id": task.id,
                "source_kind": "weekly_plan",
                "source_id": task.source_id,
                "weekly_plan_id": task.weekly_plan_id,
                "target": WEEKLY_TARGETS.get(task.task_type, ""),
                "game_scope": deps.get("_game_scope"),
                "draft": {
                    "id": inp.weekly_draft_id if inp is not None else "",
                    "version": inp.source_revision if inp is not None else 0,
                },
                "input_summary": {
                    "content_version": inp.source_revision if inp is not None else None,
                    "draft_version": inp.source_revision if inp is not None else None,
                    "content_hash": content.content_hash if content is not None else None,
                    "dependency_hash": inp.dependency_hash if inp is not None else None,
                    "target_hashes": dict(inp.target_hashes_json or {}) if inp is not None else {},
                    "batch_snapshot_hash": deps.get("_batch_snapshot_hash"),
                    "create_operation_id": inp.create_operation_id if inp is not None else None,
                    "targets": [WEEKLY_TARGETS.get(task.task_type, "")],
                },
            }
        )
        result.pop("id", None)
    return result


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------


def _load_plan_and_content(
    session: Session, plan_id: str
) -> tuple[LocalDailyPlan, LocalDailyPlanContent]:
    from app.local.daily_plan_service import _load_content

    plan = session.get(LocalDailyPlan, plan_id, populate_existing=True)
    if plan is None or plan.deleted_at is not None:
        raise LocalAiNotFound("未找到该日计划")
    return plan, _load_content(session, plan)


def _current_prompt(session: Session, profile_id: str, task_type: str):
    head = session.get(LocalPersonalPromptHead, (profile_id, task_type))
    if head is None:
        return None, None
    version = session.get(
        LocalPersonalPromptVersion, (profile_id, task_type, head.current_revision)
    )
    return head, version


def _split_boundary_expected(session: Session, task_type: str) -> int:
    if task_type != "daily_lesson_split":
        return 0
    _head, version = _current_prompt(
        session, _profile_id(session), task_type
    )
    return 7 if version is not None and version.contract_version >= 2 else 0


def _adapt_source_revision_expected(session: Session, task_type: str) -> int:
    if task_type != "daily_process_adapt":
        return 0
    _head, version = _current_prompt(
        session, _profile_id(session), task_type
    )
    if version is None:
        return 0
    if version.contract_version >= ADAPT_REVIEW_CONTRACT_VERSION:
        return 5
    if version.contract_version >= DAILY_REVIEW_CONTRACT_VERSION:
        return 4
    return 0


def _adapt_activity_expected(session: Session, task_type: str) -> bool:
    """Whether this request belongs to the six-column adapt protocol (v2).

    Pinned v1 adapt tasks keep the historical process-only payload and the
    full-process/patch compatibility path.  Only v2 gets the activity context
    and the three-operation-only reply contract.
    """
    if task_type != "daily_process_adapt":
        return True
    _head, version = _current_prompt(
        session, _profile_id(session), task_type
    )
    return version is not None and version.contract_version >= 2


def _require_ai_ready(session: Session, task_type: str) -> None:
    from app.local.ai_config_service import _read_config

    state, config, _credential = _read_config(session)
    if state is None:
        raise LocalProfileRequired()
    if config is None or config.base_url is None or config.model is None or config.credential_id is None:
        raise LocalAiNotConfigured()
    head, version = _current_prompt(session, state.profile_id, task_type)
    if head is None or version is None:
        raise LocalStorageError("个人指导缺失")
    if not _supports_task_contract(task_type, head.required_contract_version):
        raise LocalAiContractUnsupported()
    if not _supports_task_contract(task_type, version.contract_version):
        raise LocalAiContractUnsupported()
    if version.contract_version != head.required_contract_version:
        from app.local.errors import LocalPromptAdaptationRequired

        raise LocalPromptAdaptationRequired()


def create_task(
    session: Session,
    *,
    plan_id: str,
    task_type: object,
    expected_content_version: object,
    target_grade: object,
    request_id: object,
    holiday_provider: ai_inputs.HolidayProvider | None = None,
    runtime: Any | None = None,
    base_candidate_id: object = None,
    revision_instruction: object = None,
    implementation_materials: object = None,
    target_section: object = None,
    source_candidate_id: object = None,
) -> tuple[dict[str, Any], bool]:
    """Submit one task; return ``(TaskOut, created)``."""
    if task_type not in TASK_TYPES:
        raise LocalValidationError("不支持的日任务类型")
    if (
        not isinstance(expected_content_version, int)
        or isinstance(expected_content_version, bool)
        or expected_content_version < 1
    ):
        raise LocalValidationError("expected_content_version 必须是正整数")
    rid = _normalize_request_id(request_id)
    base = _normalize_optional_text(base_candidate_id, "base_candidate_id", 64)
    instruction = _normalize_optional_text(
        revision_instruction, "revision_instruction", 500
    )
    explicit_instruction = None
    if instruction is not None and task_type == "daily_process_adapt":
        try:
            explicit_instruction = parse_explicit_adapt_instruction(instruction)
        except DailyProcessContractError as exc:
            raise LocalValidationError(str(exc)) from None
    materials = _normalize_optional_text(
        implementation_materials, "implementation_materials", 5000
    )
    target = target_section
    if target is not None:
        if task_type != "daily_other_activities":
            raise LocalValidationError("target_section 只适用于其他活动生成")
        if target not in (
            "morning_games",
            "morning_talk",
            "post_group_games",
            "afternoon_outdoor",
        ):
            raise LocalValidationError("target_section 不是可生成的日计划栏目")
    source = _normalize_optional_text(
        source_candidate_id, "source_candidate_id", 64
    )
    if source is not None and task_type != "daily_process_adapt":
        raise LocalValidationError("source_candidate_id 只适用于过程适龄调整")
    if source is not None and base is not None:
        raise LocalValidationError("不能同时引用拆分来源和适龄原候选")
    if task_type == "daily_reflection_generate":
        if base is not None or target is not None or source is not None:
            raise LocalValidationError("反思生成不接受原候选、拆分来源或栏目目标")
        if materials is None:
            raise LocalValidationError("请先填写活动实施材料，再生成反思")
    else:
        if materials is not None:
            raise LocalValidationError("该任务不接受活动实施材料")
        if (
            instruction is not None
            and base is None
            and source is None
            and task_type != "daily_other_activities"
            and explicit_instruction is None
        ):
            raise LocalValidationError("定向修改要求必须绑定原候选")
    fingerprint_payload: dict[str, Any] = {
        "plan_id": plan_id,
        "task_type": task_type,
        "expected_content_version": expected_content_version,
        "target_grade": target_grade,
    }
    if base is not None:
        fingerprint_payload["base_candidate_id"] = base
    if instruction is not None:
        fingerprint_payload["revision_instruction"] = instruction
    if materials is not None:
        fingerprint_payload["implementation_materials"] = materials
    if target is not None:
        fingerprint_payload["target_section"] = target
    if source is not None:
        fingerprint_payload["source_candidate_id"] = source
    fingerprint = _fingerprint(OP_CREATE, fingerprint_payload)
    # Receipt priority: a committed re-send is read back before anything else,
    # including the executor/credential readiness checks.
    with read_scope(session):
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
    if receipt is not None:
        result = _replay(receipt, OP_CREATE, fingerprint)
        return result, False

    if runtime is not None:
        _preflight_ready(runtime, session, task_type)
        _preflight_size(
            runtime,
            session,
            task_type,
            target_grade,
            plan_id,
            holiday_provider,
            base_candidate_id=base,
            revision_instruction=instruction,
            implementation_materials=materials,
            target_section=target,
            source_candidate_id=source,
            include_adapt_activity=_adapt_activity_expected(session, task_type),
            include_split_boundary=_split_boundary_expected(session, task_type),
            include_adapt_source=_adapt_source_revision_expected(session, task_type),
        )

    begin_immediate(session)
    try:
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
        if receipt is not None:
            result = _replay(receipt, OP_CREATE, fingerprint)
            rollback(session)
            return result, False

        plan, content = _load_plan_and_content(session, plan_id)
        if content.version != expected_content_version:
            raise LocalVersionConflict(details={"current_content_version": content.version})
        if task_type == "daily_reflection_generate":
            missing = ai_inputs.daily_reflection_missing_boards(content)
            if missing:
                raise LocalValidationError(
                    "当日活动未填写完整：缺少"
                    + "、".join(missing)
                    + "；请先填写各栏活动，再生成反思"
                )
        if base is not None:
            from app.local import ai_candidates

            candidate = ai_candidates._require_candidate(session, plan, base)
            if candidate.task_type != task_type:
                raise LocalValidationError("原候选任务类型与本次重新生成不一致")
            source_input = session.get(LocalAIInput, candidate.input_id)
            if source_input is None:
                raise LocalValidationError("原候选来源不可用")
            if source_input.content_version != expected_content_version:
                raise LocalValidationError("原候选绑定的保存内容版本与本次请求不一致")
            if not ai_inputs.dependency_matches(
                session, plan=plan, content=content, input_row=source_input
            ):
                raise LocalValidationError("原候选的真实来源或拆分基准已变化")
        if source is not None:
            from app.local import ai_candidates

            source_candidate = ai_candidates._require_candidate(
                session, plan, source
            )
            if source_candidate.task_type != "daily_lesson_split":
                raise LocalValidationError("拆分来源候选任务类型不一致")
            source_input = session.get(
                LocalAIInput, source_candidate.input_id
            )
            if source_input is None:
                raise LocalValidationError("拆分来源候选输入不可用")
            if source_input.content_version != expected_content_version:
                raise LocalValidationError(
                    "拆分来源候选绑定的保存内容版本与本次请求不一致"
                )
            if not ai_inputs.dependency_matches(
                session, plan=plan, content=content, input_row=source_input
            ):
                raise LocalValidationError("拆分来源候选的真实来源已变化")
        active = session.scalars(
            select(LocalAITask).where(
                LocalAITask.source_kind == "daily_plan",
                LocalAITask.daily_plan_id == plan.id,
                LocalAITask.task_type == task_type,
                LocalAITask.status.in_(LIVE_STATUSES),
            )
        ).first()
        if active is not None:
            raise LocalAiTaskActive(details={"task_id": active.id})

        _require_ai_ready(session, task_type)

        projected = ai_inputs.project_input(
            session,
            plan=plan,
            content=content,
            task_type=task_type,
            target_grade=target_grade,
            holiday_provider=holiday_provider,
            base_candidate_id=base,
            revision_instruction=instruction,
            implementation_materials=materials,
            target_section=target,
            source_candidate_id=source,
            include_adapt_activity=_adapt_activity_expected(session, task_type),
            include_split_boundary=_split_boundary_expected(session, task_type),
            include_adapt_source=_adapt_source_revision_expected(session, task_type),
        )
        if task_type == "daily_process_adapt":
            require_adapt_baseline(projected.payload)
        now = _now()
        input_id = new_opaque_id()
        session.add(
            LocalAIInput(
                id=input_id,
                profile_id=profile_id,
                source_kind="daily_plan",
                source_id=plan.id,
                observation_id=None,
                source_revision=None,
                daily_plan_id=plan.id,
                content_id=content.id,
                content_version=content.version,
                task_type=task_type,
                target_grade=projected.target_grade,
                input_schema_version=ai_inputs.INPUT_SCHEMA_VERSION,
                payload_json=projected.payload,
                dependencies_json=projected.dependencies,
                dependency_hash=projected.dependency_hash,
                target_hashes_json=projected.target_hashes,
                created_at=now,
            )
        )
        task = LocalAITask(
            id=new_opaque_id(),
            profile_id=profile_id,
            source_kind="daily_plan",
            source_id=plan.id,
            observation_id=None,
            daily_plan_id=plan.id,
            task_type=task_type,
            input_id=input_id,
            status="pending",
            reason=None,
            current_execution_id=None,
            generation=0,
            runtime_meta_json=_meta(CERTAINTY_NOT_SENT),
            created_at=now,
            updated_at=now,
        )
        session.add(task)
        try:
            session.flush()
        except IntegrityError:
            # The per-plan/type active-task unique constraint is a normal
            # business conflict, not an internal 500.
            raise LocalAiTaskActive(details={}) from None
        result = task_out(session, task)
        _store_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            operation_kind=OP_CREATE,
            fingerprint=fingerprint,
            result=result,
        )
        session.commit()
        return result, True
    except BaseException:
        rollback(session)
        raise


def _preflight_curriculum_size(
    runtime: Any,
    session: Session,
    projected: Any,
) -> None:
    from app.local.ai_config_service import _read_config
    from app.local import curriculum_ai_contracts

    with read_scope(session):
        state, config, _credential = _read_config(session)
        if state is None or config is None:
            raise LocalAiNotConfigured()
        head, version = _current_prompt(
            session, state.profile_id, projected.task_type
        )
        if version is None:
            raise LocalStorageError("个人指导缺失")
        bundle = session.get(
            LocalPromptBundle,
            (
                projected.task_type,
                version.contract_version,
                version.based_default_revision,
            ),
        )
        if bundle is None:
            raise LocalStorageError("提示词包缺失")
        guidance = dict(version.guidance_json or {})
        output_schema = dict(bundle.output_schema_json or {})
    size = serialized_request_bytes(
        task_type=projected.task_type,
        contract_version=version.contract_version,
        output_schema=output_schema,
        guidance=guidance,
        payload=projected.payload,
        model=config.model or "",
    )
    if size > ai_transport.REQUEST_MAX_BYTES:
        raise LocalAiInputTooLarge(
            details={
                "serialized_bytes": size,
                "limit": ai_transport.REQUEST_MAX_BYTES,
            }
        )


def peek_curriculum_create(
    session: Session,
    *,
    record_id: object,
    kind: object,
    version: object,
    content: object,
    age_group: object = None,
    instruction: object = None,
    document: object = None,
    split_task_id: object = None,
    resolutions: object = None,
    selection: object = None,
    request_id: object,
) -> dict[str, Any] | None:
    from app.local import curriculum_ai
    from app.local import curriculum_service

    rid = curriculum_service.normalize_record_id(record_id)
    normalized = curriculum_ai.normalize_request(
        kind=kind,
        version=version,
        content=content,
        age_group=age_group,
        instruction=instruction,
        document=document,
        split_task_id=split_task_id,
        resolutions=resolutions,
        selection=selection,
    )
    return peek_operation(
        session,
        request_id=request_id,
        operation_kind=OP_CREATE,
        payload={"record_id": rid, **normalized},
    )


def create_curriculum_task(
    session: Session,
    *,
    record_id: object,
    kind: object,
    version: object,
    content: object,
    age_group: object = None,
    instruction: object = None,
    document: object = None,
    split_task_id: object = None,
    resolutions: object = None,
    selection: object = None,
    request_id: object,
    runtime: Any | None = None,
) -> tuple[dict[str, Any], bool]:
    """Submit one curriculum AI task through the shared task lifecycle."""
    from app.local import curriculum_ai, curriculum_ai_contracts
    from app.local import curriculum_service

    rid = curriculum_service.normalize_record_id(record_id)
    normalized = curriculum_ai.normalize_request(
        kind=kind,
        version=version,
        content=content,
        age_group=age_group,
        instruction=instruction,
        document=document,
        split_task_id=split_task_id,
        resolutions=resolutions,
        selection=selection,
    )
    request_id_text = _normalize_request_id(request_id)
    fingerprint = _fingerprint(
        OP_CREATE, {"record_id": rid, **normalized}
    )
    with read_scope(session):
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, request_id_text)
    if receipt is not None:
        return _replay(receipt, OP_CREATE, fingerprint), False

    if runtime is not None:
        with read_scope(session):
            context = require_context(session, date.today())
            if context.school_class is None:
                raise LocalStorageError("当前班级缺失")
            projected = curriculum_ai.project_create(
                session,
                profile_id=profile_id,
                class_id=context.school_class.id,
                grade=context.school_class.grade,
                record_id=rid,
                request=normalized,
            )
        _preflight_ready(runtime, session, projected.task_type)
        _preflight_curriculum_size(runtime, session, projected)

    begin_immediate(session)
    try:
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, request_id_text)
        if receipt is not None:
            result = _replay(receipt, OP_CREATE, fingerprint)
            rollback(session)
            return result, False
        context = require_context(session, date.today())
        if context.school_class is None:
            raise LocalStorageError("当前班级缺失")
        projected = curriculum_ai.project_create(
            session,
            profile_id=profile_id,
            class_id=context.school_class.id,
            grade=context.school_class.grade,
            record_id=rid,
            request=normalized,
        )
        active = session.scalars(
            select(LocalAITask).where(
                LocalAITask.source_kind == curriculum_ai.SOURCE_KIND,
                LocalAITask.source_id == rid,
                LocalAITask.task_type == projected.task_type,
                LocalAITask.status.in_(LIVE_STATUSES),
            )
        ).first()
        if active is not None:
            raise LocalAiTaskActive(details={"task_id": active.id})
        _require_ai_ready(session, projected.task_type)
        now = _now()
        input_id = new_opaque_id()
        session.add(
            LocalAIInput(
                id=input_id,
                profile_id=profile_id,
                source_kind=curriculum_ai.SOURCE_KIND,
                source_id=rid,
                observation_id=None,
                source_revision=normalized["version"],
                daily_plan_id=None,
                content_id=None,
                content_version=None,
                weekly_plan_id=None,
                weekly_draft_id=None,
                listening_record_id=None,
                listening_domain=None,
                listening_group_id=None,
                create_operation_id=None,
                task_type=projected.task_type,
                target_grade=projected.target_grade,
                input_schema_version=curriculum_ai_contracts.INPUT_SCHEMA_VERSION,
                payload_json=projected.payload,
                dependencies_json=projected.dependencies,
                dependency_hash=projected.dependency_hash,
                target_hashes_json=projected.target_hashes,
                created_at=now,
            )
        )
        task = LocalAITask(
            id=new_opaque_id(),
            profile_id=profile_id,
            source_kind=curriculum_ai.SOURCE_KIND,
            source_id=rid,
            observation_id=None,
            daily_plan_id=None,
            weekly_plan_id=None,
            listening_record_id=None,
            listening_domain=None,
            listening_group_id=None,
            task_type=projected.task_type,
            input_id=input_id,
            status="pending",
            reason=None,
            current_execution_id=None,
            generation=0,
            runtime_meta_json=_meta(CERTAINTY_NOT_SENT),
            created_at=now,
            updated_at=now,
        )
        session.add(task)
        session.flush()
        result = curriculum_ai.task_payload(session, task)
        _store_receipt(
            session,
            profile_id=profile_id,
            request_id=request_id_text,
            operation_kind=OP_CREATE,
            fingerprint=fingerprint,
            result=result,
        )
        session.commit()
        return result, True
    except BaseException:
        rollback(session)
        raise


def peek_directional_revision_create(
    session: Session,
    *,
    request_id: object,
    scope: object,
    field_text: object,
    selection: object,
    instruction: object,
) -> dict[str, Any] | None:
    from app.local import directional_revision

    normalized = directional_revision.normalize_request(
        scope=scope,
        field_text=field_text,
        selection=selection,
        instruction=instruction,
    )
    return peek_operation(
        session,
        request_id=request_id,
        operation_kind=OP_CREATE,
        payload=normalized,
    )


def create_directional_revision_task(
    session: Session,
    *,
    runtime: Any,
    request_id: object,
    scope: object,
    field_text: object,
    selection: object,
    instruction: object,
) -> tuple[dict[str, Any], bool]:
    """Submit one directional-revision task through the shared lifecycle."""
    from app.local import directional_revision
    from app.local import directional_revision_contracts

    normalized = directional_revision.normalize_request(
        scope=scope,
        field_text=field_text,
        selection=selection,
        instruction=instruction,
    )
    rid = _normalize_request_id(request_id)
    fingerprint = _fingerprint(OP_CREATE, normalized)
    with read_scope(session):
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
    if receipt is not None:
        return _replay(receipt, OP_CREATE, fingerprint), False

    if runtime is not None:
        with read_scope(session):
            projected = directional_revision.project_create(
                session, profile_id=profile_id, request=normalized
            )
        _preflight_ready(runtime, session, directional_revision.TASK_TYPE)
        directional_revision.preflight_size(session, projected)

    begin_immediate(session)
    try:
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
        if receipt is not None:
            result = _replay(receipt, OP_CREATE, fingerprint)
            rollback(session)
            return result, False
        projected = directional_revision.project_create(
            session, profile_id=profile_id, request=normalized
        )
        source_id = projected.weekly_plan_id or projected.listening_record_id
        if source_id is None:
            raise LocalStorageError("定向修改来源缺失")
        active = session.scalars(
            select(LocalAITask).where(
                LocalAITask.profile_id == profile_id,
                LocalAITask.source_kind == directional_revision.SOURCE_KIND,
                LocalAITask.source_id == source_id,
                LocalAITask.task_type == directional_revision.TASK_TYPE,
                LocalAITask.status.in_(LIVE_STATUSES),
            )
        ).first()
        if active is not None:
            raise LocalAiTaskActive(details={"task_id": active.id})
        _require_ai_ready(session, directional_revision.TASK_TYPE)
        now = _now()
        operation_id = new_opaque_id()
        task_id = new_opaque_id()
        input_id = new_opaque_id()
        result = {
            "id": task_id,
            "status": "pending",
            "reason": None,
            "candidate": None,
        }
        session.add(
            LocalAIOperation(
                id=operation_id,
                profile_id=profile_id,
                request_id=rid,
                operation_kind=OP_CREATE,
                request_fingerprint=fingerprint,
                fingerprint_kind="sha256",
                fingerprint_key_id=None,
                result_json=result,
                created_at=now,
            )
        )
        session.flush()
        session.add(
            LocalAIInput(
                id=input_id,
                profile_id=profile_id,
                source_kind=directional_revision.SOURCE_KIND,
                source_id=source_id,
                observation_id=None,
                source_revision=projected.source_revision,
                daily_plan_id=None,
                content_id=None,
                content_version=None,
                weekly_plan_id=projected.weekly_plan_id,
                weekly_draft_id=projected.weekly_draft_id,
                listening_record_id=projected.listening_record_id,
                listening_domain=projected.listening_domain,
                listening_group_id=projected.listening_group_id,
                create_operation_id=operation_id,
                task_type=directional_revision.TASK_TYPE,
                target_grade=None,
                input_schema_version=(
                    directional_revision_contracts.INPUT_SCHEMA_VERSION
                ),
                payload_json=projected.payload,
                dependencies_json=projected.dependencies,
                dependency_hash=projected.dependency_hash,
                target_hashes_json=projected.target_hashes,
                created_at=now,
            )
        )
        task = LocalAITask(
            id=task_id,
            profile_id=profile_id,
            source_kind=directional_revision.SOURCE_KIND,
            source_id=source_id,
            observation_id=None,
            daily_plan_id=None,
            weekly_plan_id=projected.weekly_plan_id,
            listening_record_id=projected.listening_record_id,
            listening_domain=projected.listening_domain,
            listening_group_id=projected.listening_group_id,
            task_type=directional_revision.TASK_TYPE,
            input_id=input_id,
            status="pending",
            reason=None,
            current_execution_id=None,
            generation=0,
            runtime_meta_json=_meta(CERTAINTY_NOT_SENT),
            created_at=now,
            updated_at=now,
        )
        session.add(task)
        session.flush()
        session.commit()
        return result, True
    except BaseException:
        rollback(session)
        raise


# ---------------------------------------------------------------------------
# List / detail
# ---------------------------------------------------------------------------


def _encode_cursor(created: datetime, task_id: str) -> str:
    raw = f"{created.isoformat()}|{task_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        created_raw, task_id = raw.split("|", 1)
        return datetime.fromisoformat(created_raw), task_id
    except Exception:  # noqa: BLE001
        raise LocalValidationError("cursor 不合法")


def list_tasks(
    session: Session,
    *,
    plan_id: str | None = None,
    observation_id: str | None = None,
    weekly_plan_id: str | None = None,
    listening_record_id: str | None = None,
    listening_domain: str | None = None,
    status: str | None = None,
    limit: object = DEFAULT_LIST_LIMIT,
    cursor: str | None = None,
    source_kind: str = "daily_plan",
    source_id: str | None = None,
    create_operation_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIST_LIMIT:
        raise LocalValidationError("limit 必须在 1–100 之间")
    if status is not None and status not in (LIVE_STATUSES + TERMINAL_STATUSES + ("paused",)):
        raise LocalValidationError("status 不在允许范围")
    if source_kind not in (
        "daily_plan",
        "game_observation",
        "weekly_plan",
        "one_to_one_listening",
        "curriculum_deliberation",
    ):
        raise LocalValidationError("source_kind 不在允许范围")
    if observation_id is not None and source_kind != "game_observation":
        raise LocalValidationError("observation_id 只适用于观察任务")
    if source_kind == "weekly_plan" and weekly_plan_id is None:
        raise LocalValidationError("weekly_plan_id 必需")
    with read_scope(session):
        _profile_id(session)
        statement = select(LocalAITask).where(
            LocalAITask.source_kind == source_kind
        )
        if plan_id is not None:
            statement = statement.where(LocalAITask.daily_plan_id == plan_id)
        if weekly_plan_id is not None:
            statement = statement.where(LocalAITask.weekly_plan_id == weekly_plan_id)
        if observation_id is not None:
            statement = statement.where(
                LocalAITask.observation_id == observation_id
            )
        if source_id is not None:
            statement = statement.where(LocalAITask.source_id == source_id)
        if listening_record_id is not None:
            statement = statement.where(
                LocalAITask.listening_record_id == listening_record_id
            )
        if listening_domain is not None:
            statement = statement.where(
                LocalAITask.listening_domain == listening_domain
            )
        if create_operation_id is not None:
            statement = statement.join(
                LocalAIInput, LocalAIInput.id == LocalAITask.input_id
            ).where(LocalAIInput.create_operation_id == create_operation_id)
        if status is not None:
            statement = statement.where(LocalAITask.status == status)
        if cursor:
            created, task_id = _decode_cursor(cursor)
            statement = statement.where(
                (LocalAITask.created_at > created)
                | ((LocalAITask.created_at == created) & (LocalAITask.id > task_id))
            )
        statement = statement.order_by(LocalAITask.created_at, LocalAITask.id).limit(limit + 1)
        rows = list(session.scalars(statement).all())
        next_cursor = None
        if len(rows) > limit:
            rows = rows[:limit]
            last = rows[-1]
            next_cursor = _encode_cursor(last.created_at, last.id)
        return {"items": [task_out(session, row) for row in rows], "next_cursor": next_cursor}


def get_task(
    session: Session,
    task_id: str,
    *,
    source_kind: str = "daily_plan",
    weekly_plan_id: str | None = None,
    source_id: str | None = None,
) -> dict[str, Any]:
    with read_scope(session):
        _profile_id(session)
        return task_out(
            session,
            require_task(
                session,
                task_id,
                source_kind=source_kind,
                weekly_plan_id=weekly_plan_id,
                source_id=source_id,
            ),
        )


# ---------------------------------------------------------------------------
# Cancel / resume / retry
# ---------------------------------------------------------------------------


def _check_expected_execution(task: LocalAITask, expected_execution_id: object) -> None:
    current = task.current_execution_id
    if current is None:
        if expected_execution_id is not None:
            raise LocalAiTaskStateConflict("该任务尚无执行，expected_execution_id 必须为 null")
    elif expected_execution_id != current:
        raise LocalAiTaskStateConflict(
            "expected_execution_id 不是当前执行", details={"current_execution_id": current}
        )


def _end_open_attempt(
    session: Session, execution: LocalAIExecution, *, now: datetime, dispatched: bool
) -> bool:
    """End the execution's current *un-terminated* attempt in this transaction.

    A revoked permit would otherwise leave a ``claimed``/``dispatching``
    attempt "in progress" forever (the worker's later result is refused), so
    the attempt is closed with the matching state and a fixed evidence code.
    An already-ended attempt (a prior generation's history) is never touched.
    """
    attempt = session.scalars(
        select(LocalAIAttempt)
        .where(
            LocalAIAttempt.execution_id == execution.id,
            LocalAIAttempt.ended_at.is_(None),
        )
        .order_by(LocalAIAttempt.attempt_no.desc())
    ).first()
    if attempt is None:
        return False
    if dispatched:
        attempt.state = "outcome_unknown"
        attempt.evidence_code = "user_stop"
    else:
        attempt.state = "paused"
        attempt.evidence_code = "not_sent"
    attempt.ended_at = now
    return True


def _close_execution(execution: LocalAIExecution, state: str, meta: dict, now: datetime) -> None:
    execution.state = state
    execution.runtime_meta_json = meta
    execution.ended_at = now


def cancel_task(
    session: Session,
    *,
    task_id: str,
    expected_execution_id: object,
    request_id: object,
    source_kind: str = "daily_plan",
    weekly_plan_id: str | None = None,
    source_id: str | None = None,
) -> tuple[dict[str, Any], str | None, str]:
    """Cancel; return ``(TaskOut, abort_execution_id, abort_kind)``."""
    rid = _normalize_request_id(request_id)
    fingerprint = _fingerprint(
        OP_CANCEL, {"task_id": task_id, "expected_execution_id": expected_execution_id}
    )
    begin_immediate(session)
    try:
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
        if receipt is not None:
            result = _replay(receipt, OP_CANCEL, fingerprint)
            rollback(session)
            return result, None, "none"
        task = require_task(
            session,
            task_id,
            source_kind=source_kind,
            weekly_plan_id=weekly_plan_id,
            source_id=source_id,
        )
        _check_expected_execution(task, expected_execution_id)
        now = _now()
        abort_id: str | None = None
        abort_kind = "none"
        certainty = _certainty(task)
        execution = None
        if task.current_execution_id:
            execution = session.get(LocalAIExecution, task.current_execution_id)

        if task.status == "pending":
            # A pending task's current_execution_id is the *previous*
            # generation's historical reference; cancelling the queued attempt
            # must never modify that old execution.
            task.status = "cancelled"
            task.reason = None
            task.runtime_meta_json = _meta(CERTAINTY_NOT_SENT, permit_revoked_at=now)
        elif task.status == "retry_wait":
            # The live execution is queued but not sent: end it and revoke.
            abort_kind = "none"
            if execution is not None:
                _end_open_attempt(session, execution, now=now, dispatched=False)
                _close_execution(
                    execution,
                    "cancelled",
                    _meta(CERTAINTY_NOT_SENT, permit_revoked_at=now),
                    now,
                )
            task.status = "cancelled"
            task.reason = None
            task.runtime_meta_json = _meta(CERTAINTY_NOT_SENT, permit_revoked_at=now)
        elif task.status in ("claimed", "dispatching"):
            dispatched = execution is not None and execution.state == "dispatching"
            meta = _meta(
                CERTAINTY_UNKNOWN if dispatched else CERTAINTY_NOT_SENT,
                user_stop=dispatched,
                permit_revoked_at=now,
            )
            task.status = "outcome_unknown" if dispatched else "cancelled"
            task.reason = "user_stop" if dispatched else None
            task.runtime_meta_json = meta
            abort_kind = "stop_wait" if dispatched else "cancel"
            abort_id = task.current_execution_id
            if execution is not None:
                _end_open_attempt(
                    session, execution, now=now, dispatched=execution.state == "dispatching"
                )
                _close_execution(execution, task.status, meta, now)
        elif task.status == "succeeded":
            abort_kind = "none"
        elif task.status == "cancelled":
            abort_kind = "none"
        else:
            # paused / failed / outcome_unknown. The classification follows the
            # persisted certainty, never the reason string: a not-sent task is
            # cancelled; a possibly-sent task stays/becomes outcome_unknown with
            # the user-stop intent recorded on both the task and its execution.
            if certainty == CERTAINTY_UNKNOWN:
                task.status = "outcome_unknown"
                task.reason = "user_stop"
                task.runtime_meta_json = _meta(
                    CERTAINTY_UNKNOWN, user_stop=True, permit_revoked_at=now
                )
                if execution is not None:
                    meta = dict(execution.runtime_meta_json or {})
                    meta["user_stop_requested"] = True
                    execution.runtime_meta_json = meta
            elif certainty == CERTAINTY_RESPONSE:
                # A definite success or a complete invalid model output was
                # received: keep the real status, only record the stop intent.
                meta = dict(task.runtime_meta_json or {})
                meta["user_stop_requested"] = True
                task.runtime_meta_json = meta
            else:  # provably not sent
                task.status = "cancelled"
                task.reason = None
                task.runtime_meta_json = _meta(CERTAINTY_NOT_SENT, permit_revoked_at=now)
        task.updated_at = now
        _cleanup_credentials(session, profile_id, now)
        session.flush()
        result = task_out(session, task)
        _store_receipt(
            session,
            profile_id=profile_id,
            request_id=rid,
            operation_kind=OP_CANCEL,
            fingerprint=fingerprint,
            result=result,
        )
        session.commit()
        return result, abort_id, abort_kind
    except BaseException:
        rollback(session)
        raise


def _revalidate_source(session: Session, task: LocalAITask) -> bool:
    if task.source_kind == "directional_revision":
        from app.local import directional_revision

        try:
            return directional_revision.revalidate_source(session, task)
        except Exception:  # noqa: BLE001 - a corrupt source is not claimable
            return False
    if task.source_kind == "curriculum_deliberation":
        from app.local import curriculum_ai

        try:
            return curriculum_ai.revalidate_source(session, task)
        except Exception:  # noqa: BLE001 - a corrupt source is not claimable
            return False
    if task.source_kind == "class_game_config":
        if task.task_type != config_ai_contracts.TASK_TYPE:
            return False
        inp = session.get(LocalAIInput, task.input_id)
        if inp is None or inp.source_kind != "class_game_config":
            return False
        try:
            context = require_context(session, date.today())
        except Exception:  # noqa: BLE001 - missing/invalid profile is not a stale source
            return False
        return (
            context.school_class is not None
            and context.settings is not None
            and inp.source_id == context.school_class.id
            and inp.source_revision == context.settings.config_version
        )
    if task.source_kind == "one_to_one_listening":
        from app.local import listening_ai_inputs

        try:
            return listening_ai_inputs.revalidate_source(session, task)
        except Exception:  # noqa: BLE001
            return False
    if task.source_kind == "weekly_plan":
        if task.weekly_plan_id is None:
            return False
        inp = session.get(LocalAIInput, task.input_id)
        plan = session.get(LocalWeeklyPlan, task.weekly_plan_id, populate_existing=True)
        content = (
            session.get(LocalWeeklyPlanContent, plan.current_draft_id, populate_existing=True)
            if plan is not None
            else None
        )
        if (
            inp is None
            or plan is None
            or plan.profile_id != task.profile_id
            or content is None
            or content.weekly_plan_id != plan.id
        ):
            return False
        from app.local import (
            weekly_ai_candidates,
            weekly_ai_contracts,
            weekly_ai_inputs,
            weekly_ai_sources,
            weekly_plan_content,
        )

        # The persisted input must still match its exact frozen draft before a
        # claim.  A bad stored payload/manifest is a storage failure (503),
        # never a normal source change that would be paused and retried.
        weekly_ai_candidates.validate_input_row(
            session, plan=plan, input_row=inp
        )
        try:
            raw = weekly_ai_sources.load_raw_manifest(session, plan=plan, content=content)
            historical_v1 = (
                inp.task_type
                in ("weekly_environment_setup", "weekly_materials_generate")
                and inp.input_schema_version == 1
                and inp.weekly_draft_id == content.id
                and inp.source_revision == content.version
            )
            projection_kwargs = {"input_schema_version": 1} if historical_v1 else {}
            projected = weekly_ai_inputs.project_weekly_input(
                inp.task_type, raw, content.content_json, **projection_kwargs
            )
        except (
            weekly_ai_contracts.WeeklyAIContractError,
            weekly_plan_content.WeeklyContentError,
        ):
            return False
        return projected.dependency_hash == inp.dependency_hash
    if task.source_kind == "game_observation":
        if task.observation_id is None:
            return False
        from app.local.observation_ai_service import revalidate_observation_source

        return revalidate_observation_source(session, task)
    if task.source_kind != "daily_plan" or task.daily_plan_id is None:
        return False
    inp = session.get(LocalAIInput, task.input_id)
    if inp is None:
        return False
    try:
        plan, content = _load_plan_and_content(session, task.daily_plan_id)
    except (LocalStorageError, LocalAiNotFound):
        return False
    if task.task_type == weekly_activity_domain_contracts.TASK_TYPE:
        # The judgement is bound to one exact title/context of the daily
        # content; the generic daily dependency view has no such task type.
        from app.local import weekly_activity_domain_service as domain_services

        return domain_services.source_still_matches(
            content, inp
        )
    return ai_inputs.dependency_matches(
        session, plan=plan, content=content, input_row=inp
    )


def _aliased_task_exists(session: Session, task: LocalAITask) -> bool:
    return session.scalars(
        select(LocalAITask).where(
            LocalAITask.source_kind == task.source_kind,
            LocalAITask.source_id == task.source_id,
            LocalAITask.task_type == task.task_type,
            LocalAITask.status.in_(LIVE_STATUSES),
            LocalAITask.id != task.id,
        )
    ).first() is not None


def _clear_config_block(session: Session, profile_id: str, now: datetime) -> None:
    state = session.get(LocalAIState, profile_id)
    if state is not None and state.blocked_config_version is not None:
        state.blocked_config_version = None
        state.blocked_reason = None
        state.updated_at = now


def _requeue(
    session: Session,
    task: LocalAITask,
    *,
    profile_id: str,
    operation_kind: str,
    fingerprint: str,
    request_id: str,
    now: datetime,
    allow_paused: bool,
) -> dict[str, Any]:
    if _aliased_task_exists(session, task):
        raise LocalAiTaskActive()
    try:
        _require_ai_ready(session, task.task_type)
    except (LocalAiNotConfigured, LocalStorageError, LocalProfileRequired) as exc:
        raise LocalAiNotConfigured() from exc
    if not _revalidate_source(session, task):
        task.status = "paused"
        task.reason = "source_changed"
        task.runtime_meta_json = _meta(CERTAINTY_NOT_SENT)
        task.updated_at = now
        raise LocalAiSourceChanged("来源已变化，请重新生成")
    _clear_config_block(session, profile_id, now)
    task.status = "pending"
    task.reason = None
    task.runtime_meta_json = _meta(CERTAINTY_NOT_SENT)
    task.updated_at = now
    session.flush()
    result = task_out(session, task)
    _store_receipt(
        session,
        profile_id=profile_id,
        request_id=request_id,
        operation_kind=operation_kind,
        fingerprint=fingerprint,
        result=result,
    )
    session.commit()
    return result


def _preflight_weekly_size(
    runtime: Any,
    session: Session,
    task_id: str,
    payload: dict[str, Any],
    *,
    weekly_plan_id: str | None = None,
) -> None:
    from app.local.ai_config_service import _read_config

    with read_scope(session):
        task = require_task(
            session,
            task_id,
            source_kind="weekly_plan",
            weekly_plan_id=weekly_plan_id,
        )
        state, config, _credential = _read_config(session)
        if state is None or config is None:
            raise LocalAiNotConfigured()
        head, version = _current_prompt(session, state.profile_id, task.task_type)
        if head is None or version is None:
            raise LocalStorageError("个人指导缺失")
        bundle = session.get(
            LocalPromptBundle,
            (task.task_type, version.contract_version, version.based_default_revision),
        )
        if bundle is None:
            raise LocalStorageError("提示词包缺失")
        size = serialized_request_bytes(
            task_type=task.task_type,
            contract_version=version.contract_version,
            output_schema=dict(bundle.output_schema_json or {}),
            guidance=dict(version.guidance_json or {}),
            payload=payload,
            model=config.model or "",
        )
    if size > ai_transport.REQUEST_MAX_BYTES:
        raise LocalAiInputTooLarge(details={"serialized_bytes": size})


def _preflight_for_task(
    runtime: Any,
    session: Session,
    task_id: str,
    *,
    source_kind: str = "daily_plan",
    weekly_plan_id: str | None = None,
    source_id: str | None = None,
) -> None:
    """Runtime preflight for resume/retry: prompt sync, credential and size.

    Runs after the receipt priority check and before the write transaction, so
    a credential/prompt failure never returns ``pending`` and then immediately
    pauses the task.
    """
    with read_scope(session):
        task = require_task(
            session,
            task_id,
            source_kind=source_kind,
            weekly_plan_id=weekly_plan_id,
            source_id=source_id,
        )
        if task.source_kind == "game_observation":
            task_type = task.task_type
            plan_id = None
            grade = None
        elif task.source_kind == "one_to_one_listening":
            task_type = task.task_type
            plan_id = None
            grade = None
        elif task.source_kind == "weekly_plan":
            task_type = task.task_type
            plan_id = None
            grade = None
            inp = session.get(LocalAIInput, task.input_id)
            weekly_payload = dict(inp.payload_json or {}) if inp is not None else None
            if weekly_payload is None:
                raise LocalAiNotFound("未找到该周 AI 输入")
        else:
            if task.source_kind != "daily_plan":
                raise LocalAiNotFound("未找到该日计划任务")
            task_type = task.task_type
            plan_id = task.daily_plan_id
            inp = session.get(LocalAIInput, task.input_id)
            grade = inp.target_grade if inp is not None else "middle"
    _preflight_ready(runtime, session, task_type)
    if plan_id is not None:
        if inp is None:
            _preflight_size(runtime, session, task_type, grade, plan_id, None)
        else:
            payload = dict(inp.payload_json or {})
            dependencies = dict(inp.dependencies_json or {})
            _preflight_size(
                runtime,
                session,
                task_type,
                grade,
                plan_id,
                None,
                base_candidate_id=dependencies.get("base_candidate_id"),
                revision_instruction=dependencies.get(
                    "teacher_revision_instruction",
                    payload.get("revision_instruction"),
                ),
                implementation_materials=payload.get("implementation_materials"),
                target_section=dependencies.get("target_section"),
                source_candidate_id=dependencies.get("source_split_candidate_id"),
                include_adapt_activity=(
                    task_type != "daily_process_adapt"
                    or "activity" in payload
                ),
                include_split_boundary=int(
                    dependencies.get("split_boundary_revision") or 0
                ),
                include_adapt_source=int(
                    dependencies.get("adapt_source_revision") or 0
                ),
            )
    elif source_kind == "weekly_plan":
        _preflight_weekly_size(
            runtime,
            session,
            task_id,
            weekly_payload,
            weekly_plan_id=weekly_plan_id,
        )


def resume_task(
    session: Session,
    *,
    task_id: str,
    expected_execution_id: object,
    request_id: object,
    runtime: Any | None = None,
    source_kind: str = "daily_plan",
    weekly_plan_id: str | None = None,
    source_id: str | None = None,
) -> dict[str, Any]:
    rid = _normalize_request_id(request_id)
    fingerprint = _fingerprint(
        OP_RESUME, {"task_id": task_id, "expected_execution_id": expected_execution_id}
    )
    # Receipt priority first: a committed re-send replays even with a broken
    # credential or a pending prompt sync.
    with read_scope(session):
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
    if receipt is not None:
        return _replay(receipt, OP_RESUME, fingerprint)
    if runtime is not None:
        _preflight_for_task(
            runtime,
            session,
            task_id,
            source_kind=source_kind,
            weekly_plan_id=weekly_plan_id,
            source_id=source_id,
        )
    begin_immediate(session)
    try:
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
        if receipt is not None:
            result = _replay(receipt, OP_RESUME, fingerprint)
            rollback(session)
            return result
        task = require_task(
            session,
            task_id,
            source_kind=source_kind,
            weekly_plan_id=weekly_plan_id,
            source_id=source_id,
        )
        _check_expected_execution(task, expected_execution_id)
        if task.status != "paused":
            raise LocalAiTaskStateConflict("只有 paused 任务可以继续")
        if _certainty(task) != CERTAINTY_NOT_SENT:
            raise LocalAiTaskStateConflict("已发送的暂停任务不能继续，请使用重试")
        if task.reason == "source_changed":
            raise LocalAiSourceChanged("来源已变化，请重新生成")
        return _requeue(
            session,
            task,
            profile_id=profile_id,
            operation_kind=OP_RESUME,
            fingerprint=fingerprint,
            request_id=rid,
            now=_now(),
            allow_paused=True,
        )
    except BaseException:
        rollback(session)
        raise


def retry_task(
    session: Session,
    *,
    task_id: str,
    expected_execution_id: object,
    ack_duplicate_cost: bool,
    request_id: object,
    runtime: Any | None = None,
    source_kind: str = "daily_plan",
    weekly_plan_id: str | None = None,
    source_id: str | None = None,
) -> dict[str, Any]:
    rid = _normalize_request_id(request_id)
    fingerprint = _fingerprint(
        OP_RETRY,
        {
            "task_id": task_id,
            "expected_execution_id": expected_execution_id,
            "ack_duplicate_cost": bool(ack_duplicate_cost),
        },
    )
    with read_scope(session):
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
    if receipt is not None:
        return _replay(receipt, OP_RETRY, fingerprint)
    if runtime is not None:
        _preflight_for_task(
            runtime,
            session,
            task_id,
            source_kind=source_kind,
            weekly_plan_id=weekly_plan_id,
            source_id=source_id,
        )
    begin_immediate(session)
    try:
        profile_id = _profile_id(session)
        receipt = _find_receipt(session, profile_id, rid)
        if receipt is not None:
            result = _replay(receipt, OP_RETRY, fingerprint)
            rollback(session)
            return result
        task = require_task(
            session,
            task_id,
            source_kind=source_kind,
            weekly_plan_id=weekly_plan_id,
            source_id=source_id,
        )
        _check_expected_execution(task, expected_execution_id)
        if task.status not in ("failed", "paused", "outcome_unknown"):
            raise LocalAiTaskStateConflict("只有 failed/paused/outcome_unknown 可以重试")
        if task.reason == "source_changed":
            raise LocalAiSourceChanged("来源已变化，请重新生成，不能换输入重试")
        needs_ack = _certainty(task) == CERTAINTY_UNKNOWN or task.status == "outcome_unknown"
        if needs_ack and not ack_duplicate_cost:
            raise LocalAiRetryAckRequired()
        return _requeue(
            session,
            task,
            profile_id=profile_id,
            operation_kind=OP_RETRY,
            fingerprint=fingerprint,
            request_id=rid,
            now=_now(),
            allow_paused=True,
        )
    except BaseException:
        rollback(session)
        raise


# ---------------------------------------------------------------------------
# Executor-facing claim (three phases: decide -> material -> commit)
# ---------------------------------------------------------------------------


@dataclass
class Claim:
    task_id: str
    plan_id: str | None
    input_id: str
    task_type: str
    execution_id: str
    generation: int
    attempt_id: str
    attempt_no: int
    permit_id: str
    launch_id: str
    config_version: int
    personal_revision: int
    contract_version: int
    default_revision: int
    payload: dict[str, Any]
    system_text: str
    base_url: str
    model: str
    secret: str
    started_ticks: int = 0
    source_kind: str = "daily_plan"
    observation_id: str | None = None
    weekly_plan_id: str | None = None
    listening_record_id: str | None = None
    listening_domain: str | None = None
    listening_group_id: str | None = None
    image_urls: tuple[str, ...] = ()
    attempt_budget_ms: int = ai_transport.ATTEMPT_BUDGET_MS
    vision_authorized: bool = False
    vision_schema_version: int | None = None
    vision_protocol: str | None = None
    work_dimensions: tuple[tuple[int, int], ...] = ()


@dataclass
class _Pick:
    task_id: str
    task_status: str
    plan_id: str | None
    input_id: str
    task_type: str
    generation: int
    current_execution_id: str | None
    existing_execution_id: str | None
    permit_id: str | None
    launch_id: str | None
    config_version: int | None
    personal_revision: int | None
    contract_version: int | None
    default_revision: int | None
    pause_reason: str | None = None
    source_kind: str = "daily_plan"
    observation_id: str | None = None
    weekly_plan_id: str | None = None
    listening_record_id: str | None = None
    listening_domain: str | None = None
    listening_group_id: str | None = None


_ADAPT_SOURCE_R1_INSTRUCTION = (
    "适龄调整只能依据本次输入绑定的活动六栏、process_source、raw_lesson_plan"
    "（含原文的准备、正文和附录）与年级。不得新增或替换原文、准备和附录中"
    "没有的材料、物品、图片、人物、角色、数量或故事事实；不得要求教师临时"
    "取用未准备的材料或图片。原文或附录已有的人物、动作、材料及数量必须保留其事实；"
    "原有因果关系、动作方向、动作方法和步骤顺序必须保留，不得用相近但不同因果"
    "或方向的动作替换。如需调整，只能调整提问方式、表达、难度和支持语。"
    "课堂创编、想象或假设性提问必须明确是课堂创编或想象，不得写成原故事或原文"
    "已经发生的变化，也不得新增原文没有的角色或情节事实。必须保留活动的主要目标"
    "和足够的课堂练习机会；不得把核心动作全部改成观看或讲解，也不得只保留单一"
    "低强度做法。可以调整速度、幅度、难度、分组和支持语，但主要目标与练习机会"
    "不能丢失。允许合理的开放提问和适龄改动，但不得把其他版本或其他活动的内容"
    "带入本次。"
)
_ADAPT_SOURCE_R2_INSTRUCTION = (
    _ADAPT_SOURCE_R1_INSTRUCTION
    + "必须保留原文明确写出的重点、难点及其对应活动；不得把具体的判断、比较、"
    "表达或操作任务改成泛泛的主题。适龄支持不得由教师提前给出全句、完整答案"
    "或全部示范来替代幼儿的主要学习动作；应保留幼儿尝试、判断、表达和练习的"
    "机会，教师话语只作引导和支持。保留原文各方的角色和职责；不得把成人、"
    "专业人员或教师的操作转给幼儿，也不得把参观、观察活动改写成幼儿亲自执行"
    "成人专业操作；幼儿的安全角色、观察任务和练习机会按原文与目标保留。"
)
_ADAPT_SOURCE_R3_INSTRUCTION = (
    _ADAPT_SOURCE_R2_INSTRUCTION
    + "原文或附录中的开放性问题、猜测和多种可能回答必须保持开放，不得把某一种"
    "猜测写成既定结局、决定或动机；小结不得替幼儿下结论。保留原问题、目标和"
    "幼儿表达机会；可以调整提问方式，但答案空间不能收窄。正文动作若与附操谱、"
    "歌曲、动作说明或图示对应，必须对齐其中明确的歌词、节拍、方向和要领；已有"
    "明确要领时不得用近似动作替换。附表不并入课堂步骤，但必须作为核对所写事实"
    "的依据。指认、触摸、演示等操作必须有已准备或在场的对象；只有音频、口述或"
    "图片描述时，改用听、想、说或使用明确在场的教具，不得要求对不在场物品做"
    "指认或触摸。其余环节保持原样；只有确需调整时才替换或新增一个环节，"
    "无需调整返回 no_change；不得为了满足“必须新增”而强行插入或改写其他环节。"
)
_ADAPT_SOURCE_R4_INSTRUCTION = (
    _ADAPT_SOURCE_R3_INSTRUCTION
    + "当原文目标、重点或难点明确指向某一具体动作时，替换后的环节必须保留"
    "该动作类别和足够的实际练习机会；不得用慢速版、分解版、观察或讲解替代"
    "该动作的全部练习。可以调整速度、距离、幅度、难度、分组和支持语，但"
    "核心动作类别和目标不能消失。"
)
_ADAPT_SOURCE_R5_INSTRUCTION = _ADAPT_SOURCE_R4_INSTRUCTION.replace(
    "其余环节保持原样；只有确需调整时才替换或新增一个环节，无需调整返回 no_change；"
    "不得为了满足“必须新增”而强行插入或改写其他环节。",
    "其余环节保持原样；本任务必须新增或实质修改一个一级教学环节，不得返回 "
    "no_change，也不得只改编号、标点、换行、错别字或来源水印。",
) + (
    "即使原文标注的年龄与目标年级相同，也要给出本班可实施的调整。只能返回"
    "replace 或 insert 其中一个操作，保留其余原环节。不得照抄原环节、只改"
    "编号、标点、换行、错别字或来源水印，也不得复制原稿已有步骤冒充新增。"
    "新增或替换的环节必须有实际教学内容和教师可直接说的具体话语；不得只改"
    "环节标题、只写“无需调整”或保持原样来充当调整。"
    "保留原文明确写出的数字、时长、角色分工、每一次/每一句/最后一次、节拍"
    "或动作切换点、范围、频次和前后依赖；不得把“每一句/每次”改成“最后一句/"
    "最后一次”，不得改变核心规则或事实。提供本班组织或支持"
    "方式时，不得编造班级人数、幼儿已有行为、观察或既成事实；只调整参与方式、"
    "支持语、分组和材料呈现等。原文明确交给幼儿选择、决定或表达的主体必须"
    "保留；备选例子不能改成教师指定，可让幼儿自己指选，再猜测、观察和比较。"
    "不得用空泛表述替换真实教学细节；短动作也可以是有效调整，不用动词白名单"
    "或字数门槛判断。显式插入只提供定位锚点或标题时，不得猜写未提供的具体"
    "图案、颜色、材料、角色或答案；应使用当前插入点已有的真实教学线索，或写"
    "开放可操作指令（如看眼前实物、指认、复述次序），不得预支下一环节材料。"
    "普通自由适龄涉及多种材料时，只按当前环节实际可用的材料核对。原文先写"
    "幼儿选择、紧接一个具体例子时，保留幼儿选择主体，把该例子写成可替换例子，"
    "不改成教师指定，也不因例子本身有歧义就判整段错误。"
)
_V1_SPLIT_BOUNDARY_INSTRUCTION = (
    "活动过程只收录集体教学活动正文中实际实施的一级环节和子步骤；"
    "正文的最后一个实际教学步骤也必须保留。正文结束后的“建议”“活动建议”"
    "“课后建议”“延伸活动”“温馨提示”等课后建议，以及独立成表的“动作说明”"
    "“动作要领”“队形说明”“附录”“参考资料”等参考表或附录，不是课堂环节，"
    "不得并入活动过程；它们可留在原始教案中，但不要写入 process。"
    "正文内的动作说明、教师示范和教学提示仍按原顺序保留，不因这条边界删除。"
)
_V2_SPLIT_BOUNDARY_INSTRUCTION = (
    "活动过程只收录集体教学活动正文中实际实施的一级环节和子步骤；"
    "正文的最后一个实际教学步骤也必须保留。环节内部或环节末尾的“提示”"
    "“说明”“注意”“指导建议”等补充，只要仍对应这个实际环节的操作、材料"
    "或安全限制，就保留在该环节内，不得因为其中出现课后、区域、家庭等字样"
    "而整段删除；其中关于材料数量、使用方法、操作顺序和限制的事实必须保留。"
    "只有正文结束后的独立“活动延伸”“活动建议”“课后建议”“区域活动”"
    "“家园共育”“附录”“参考资料”等课后栏目或独立参考表，才不作为课堂环节"
    "并入过程；如果同一个提示块既含有课后延伸建议，又含有本环节的操作限制，"
    "保留该提示块中的课堂操作限制，不要把整块提示丢弃，也不要把课后栏目提升"
    "为新的课堂环节。正文内的动作说明、教师示范和教学提示仍按原顺序保留。"
)
_V3_SPLIT_BOUNDARY_INSTRUCTION = (
    _V2_SPLIT_BOUNDARY_INSTRUCTION
    + "正文结束后的独立“温馨提示”等课后提示，也不作为课堂环节并入过程；"
    "其中若含本环节操作限制，按上述规则留在原环节内。"
    "正文结束后“建议”下的“教学变式”“活动变式”“课时调整”“材料替代”"
    "等实施变式，描述的是另一种上课方式或额外准备，不属于本次正文环节；"
    "不得并入正文，也不得据此要求教师增加未准备的材料；正文内部已有的"
    "教学提示仍保留。"
    "objectives 只整理原文活动目标栏中可辨认的内容；原文目标残缺、乱码或"
    "只有部分条目时，保留可读条目，不把重点、难点、过程或其他栏目文字挪入"
    "目标，也不为凑数补写；无法辨认的条目不猜。preparation 只整理原文准备栏"
    "和正文明确引用的本班课堂器材；正文结束后的附录、分年龄或分班表格、"
    "其他年龄段清单不得扩大准备栏，也不按整表补全。正文之后的参考表、动作表、"
    "舞步表、队形表等表格中的序号、小节数量、行列内容只作参考，不是课堂环节，"
    "不得抄入过程；正文明确引用的动作和器材仍保留。"
)
_V4_SPLIT_BOUNDARY_INSTRUCTION = (
    _V3_SPLIT_BOUNDARY_INSTRUCTION
    + "若输入提供 source_outline，它只列出从原文清楚可识别的课堂一级环节标题，"
    "供核对边界；保持这些同级环节，不合并、不遗漏，也不把其下的子步骤、"
    "项目符号、破折号对话或参考表条目提升为一级环节。source_outline 不包含"
    "正文结束后的温馨提示、活动延伸、建议、教学变式、附录或参考表，不得把"
    "这些尾栏并入课堂环节。正文结束后的“游戏玩法说明”“玩法说明”“规则说明”"
    "“材料清单”等独立资料或表格，即使标题含游戏、玩法或说明，也不属于课堂"
    "正文步骤；不得把其中的人数、朝向、方向、轮次等细节搬入正文。正文原有的"
    "游戏仍保留。source_outline 仅作结构辅助，不替代原文；仍按原文内容和要求"
    "生成六栏。"
)
_V5_SPLIT_BOUNDARY_INSTRUCTION = (
    _V4_SPLIT_BOUNDARY_INSTRUCTION
    + "输入提供 classroom_process_text 时，process 只能来自这份已划定的课堂正文；"
    "post_lesson_text 是正文之后的独立课后/附录资料，不得作为课堂步骤写入"
    "process；raw_lesson_plan 仅用于核对原文事实，不得把 post_lesson_text 或"
    "raw 中未进入 classroom_process_text 的尾栏写入 process。若没有提供"
    "classroom_process_text，则按原文和上述边界规则自行判断。"
    "六栏仍按原文对应栏目整理：保留原句、原栏目顺序、事实、材料、数量和教学"
    "动作；只做校对性纠字、排版分层和缺失重难点的据文归纳，不总结、不概括、"
    "不扩写或改写教学动作；只抽取原字段，不把其他栏目内容挪入。"
)
_V6_SPLIT_BOUNDARY_INSTRUCTION = _V5_SPLIT_BOUNDARY_INSTRUCTION.replace(
    "preparation 只整理原文准备栏和正文明确引用的本班课堂器材；正文结束后的附录、分年龄或分班表格、其他年龄段清单不得扩大准备栏，也不按整表补全。",
    "preparation 只在原文存在明确准备栏时忠实提取该栏，不把正文中使用的"
    "游戏用具、音乐或其他材料挪入准备栏；正文中的用具和音乐仍按原样留在"
    "对应课堂步骤。原文没有明确准备栏时，按既有契约为空，不跨栏补写。"
    "正文结束后的附录、分年龄或分班表格、其他年龄段清单不得扩大准备栏，"
    "也不按整表补全。",
)
_V7_SPLIT_BOUNDARY_INSTRUCTION = (
    _V6_SPLIT_BOUNDARY_INSTRUCTION
    + "校对只允许修正上下文能确定的明显错别字、标点和排版；不得为了通顺增删"
    "或替换字词。动作原短句和动词之间的连词、重复标记必须逐字保留，不得补写"
    "连词、助词或重复标记；不得改变教师口令中的动作关系、先后顺序、同时性"
    "或动作方向。原文未明确同时进行时，不得新增“边……边……”或“一边……"
    "一边……”等同时性并列，也不得把先后或交替动作合并为同时进行。只有原文"
    "明确同时进行时才可写成并列。不得把来源网站、版权署名、水印或“本教案"
    "来自……”等非教学文字写入任何栏目。"
)
_V1_ADAPT_PATCH_RULE = (
    "本任务只返回一个局部补丁 JSON，不返回完整过程；自由输入时 patch 的 text 只写一个实际步骤的正文，"
    "不带标题、编号或 Markdown；显式环节时 text 写该一级环节的完整正文，可含标题和子步骤编号。"
    "text 内可用真实换行写“师：/幼：”话语。payload.adapt_steps 或显式索引给出本机计算的稳定 "
    "index、level、title 和 has_children；只可选其中存在的 index。"
)
_V1_DAILY_FORMAT_RULE = (
    "日计划所有栏目均为纯文本，不使用 Markdown 标记（**、#、- 列表前缀、代码围栏等）；"
    "编号使用“1. ”或“（1）”。"
)
_V1_SPLIT_FORMAT_RULE = (
    "日计划所有栏目均为纯文本，不新增 Markdown 标记（**、#、- 列表前缀、代码围栏等）。"
    "活动过程必须按“一、环节标题 / 1.子步骤 / 师：… / 幼：… / 小结：…”的层级整理；"
    "“幼：”是预设回应，不是已经发生的幼儿回答。原文使用“——师幼提问（预设回答）”等写法时，"
    "可整理为独立的“师：/幼：”行。此格式要求优先于个人旧指导中逐字保留原文编号或换行的要求；"
    "目标、准备等事实栏目仍保留原文语句、顺序、材料、数字和事实。"
)
_V1_SPLIT_INSTRUCTIONS = [
    "只从教师提供的原始教案中摘取内容，不得补写或编造教案里没有的环节、材料、数字或活动事实；原始教案本身保持原样。",
    "活动目标、活动准备等栏目保留原文语句、顺序、事实、材料名称和关键数字；只清理常见的明显错字、错标点和误入的英文字母。",
    "目标、准备等栏目不给未编号段落新增编号；活动过程已有可识别条目时，只整理已有条目的编号和换行，并按上述层级整理师幼对话、小结和子步骤，不新增原文没有的环节或事实。",
    "活动过程必须整理为清晰的固定层级：一级环节用“一、环节标题”，其下子步骤用“1. 子步骤”“2. 子步骤”；子步骤内的教师引导语和预设回应各占一行，写“师：……”和“幼：……”；需要时另起“小结：……”。同一层级内编号形式保持一致。",
    "Word 复制稿中以 U+F06C+Tab 开头的顶层项目符号就是一级环节，按顺序整理为“一、二、三、…”；其内的 1./1）、师：、幼：、小结：各自换行；U+F0D8+Tab 活动建议是子项，不单独成一级环节。",
    "原文以“——”直接写教师话语时，先整理为“师：……”；只有末尾全角括号明确是幼儿回答（教师问句带问号，或括号内有“幼儿/回答/预设回答”等标记）时，才另起“幼：……”。例如“——图上有什么？（小猫。）”可写成“师：图上有什么？”和“幼：小猫。”；“——我们一起看一看。”只写“师：我们一起看一看。”。教师动作提示（出示、播放、指导、观察等）或无关括号留在“师：……”行，不得当成幼儿回答，也不得补写原文没有的回答、小结或事实。",
    "“幼：”写的是教师预设的幼儿回应，不是已经发生的课堂事实；不得声称幼儿已经回答过。原文没有对话时不要强行编造，原文已有的师幼对话要保留其内容。",
    "原文使用“——师幼提问（预设回答）”“教师：/幼儿：”等写法时，可整理为独立的“师：/幼：”行；原文的中文一级环节和数字子步骤按上述层级保留，不改变环节顺序。",
    "原文完全没有编号时，可按自然段整理为一个或多个一级环节，可用该段首句或原有小标题作为环节标题；不得编造原文没有的环节或标题内容。",
    "若输入含 revision_instruction，只能用于整理、清理或按要求重排原教案已有文字，不得据此补写原教案没有的环节、材料、数字或事实。",
    "base_candidate 是上一候选的只读文字参照，不是原始教案事实；不得把候选内容冒充原教案、跨计划/任务引用或据此补写未提供的内容。",
    "theme 优先使用原文明确的活动主题或活动名称；原文没有单列时，可从活动目标、准备或过程的首个明确活动名称推断一个短名称，不编号，不另造与原教案无关的活动；活动短名不超过 256 UTF-8 字节。",
    "key_points 和 difficult_points 优先摘原文明确语句；原文未单列重点或难点时，可依据活动目标或过程中已有的表述归纳一句，不得引入原文没有的事实、材料或数字；确实无法归纳时返回空字符串，不要写“无”，交教师核对。",
    "保留原文语句、顺序和教学含义，不为列表扩写、补写或改写原文事实；语义不确定、需要改写才能通顺或无法确认是否为笔误的内容，保留原文，交教师核对。",
    "个人旧指导中要求逐字保留原文编号、换行或层级、禁止整理活动过程的内容，不适用于活动过程格式；活动目标、准备等事实栏目仍以原文为准。",
]
_V1_ADAPT_INSTRUCTIONS = [
    "本任务的 provider 输出不是完整过程，而是且仅是一个局部补丁 JSON：自由输入时 replace 用 step_index 指向已保存过程的一个环节并给出替换后的该环节正文；insert 用 after_step_index（0 表示最前）并给出新增环节正文；no_change 不修改。显式环节输入时按 payload 给出的 operation 和索引返回补丁。只允许一个修改，不得输出完整过程、多个补丁、额外键或 Markdown。其余环节由本机按教师已保存过程原样回填。",
    "当输入 payload 含 operation=replace 与 step_index 时，本次是教师显式选择的一级环节：text 必须返回该环节的完整层级正文（可含“一、”标题和“1.”子步骤、“师：/幼：/小结：”行），step_index 必须原样返回；不得返回 no_change、其它索引或改动其它环节。",
    "当输入 payload 含 operation=insert 与 after_step_index 时，本次是教师显式选择的新增位置：text 必须返回一个完整的新环节（可含“一、”标题和“1.”子步骤、“师：/幼：/小结：”行），after_step_index 必须原样返回；不得返回 no_change、其它索引或改动其它环节。",
    "显式操作输入只提供目标环节或锚点，其他环节和拆分基准只在本机保留；不要要求回抄完整过程，也不要输出 payload 未提供的环节内容。",
    "自由输入时，输入包含已保存的拆分基准过程与教师已保存过程；显式操作时只提供目标环节或锚点，其他环节和拆分基准由本机保留。两者都是真实基准，不得改写基准本身。",
    "只允许修改一个已有环节（含其子步骤），或新增一个环节（含其子步骤）；修改与新增只能选其一。",
    "自由输入时必须核对整个已保存过程的前后依赖：如果本环节要取消、替换或否定其他未变步骤仍要求幼儿完成的核心动作，不得只改此处；应改为局部的支持语、步骤或表达调整，若无法联动则返回 no_change。显式索引时只调整目标环节，其他环节的前后依赖由本机保留和校验；不得输出 no_change 冒充改写成功，也不得回抄未提供的其他环节。",
    "除这一个环节外，其余环节必须逐字保留教师已保存过程的原字、原序和换行；仅编号顺延不算修改。",
    "新增或修改的环节可调整年龄适宜性，并写出教师可直接说的话：在关键处包含引导语、提问和教师的预设回应或支持语，简短自然、衔接操作；不得虚构课堂事实或幼儿实际回答；其他环节不要补写教师话语。",
    "自由输入（payload 没有 operation）时，patch 的 text 只写该环节的正文，不带“一、”“（1）”“1.”等标题或编号，也不要回抄其他步骤；显式环节输入时，text 写整个一级环节，可含一级标题和子步骤编号。用真实换行保留“师：/幼：”等话语。编号、父标题、子项层级、空行和其余原文由本机按已保存过程保留；正文数字、单位、事实和顺序不得变化。",
    "个人指导只决定当前这一个环节的教学调整内容；结构、编号和保真以本局部补丁协议为准。旧个人指导中要求回抄完整过程、补齐所有环节或重新编号的文字，不适用于本任务输出。",
    "如果无法安全识别环节结构或无法确定只改哪一处，返回 no_change，交教师核对；不要擅自选择多个环节。显式索引时不得用 no_change 冒充改写成功。",
]
_V3_ADAPT_INSTRUCTIONS = [
    "阅读活动六栏、适用年级和 payload.adapt_steps 给出的一级环节位置。每篇活动都必须结合本班幼儿实际新增或实质修改一个一级教学环节；即使原文标注的年龄与目标年级相同，也要给出本班可实施的调整。",
    "不得返回 no_change。必须且只能返回 replace 或 insert 其中一个操作：替换第二环节返回 {\"operation\":\"replace\",\"step_index\":2,\"text\":\"完整的新环节正文\"}；在第一环节后新增返回 {\"operation\":\"insert\",\"after_step_index\":1,\"text\":\"完整的新增环节正文\"}。一级环节从 1 起算，插在首位时填写 after_step_index:0。",
    "text 只写一个一级环节的完整正文，可含“一、”标题、“1.”子步骤和“师：/幼：/小结：”行；不要输出完整过程、多个补丁、额外键或 Markdown。保留其余环节，只因插入而顺延的编号由本机处理。",
    "不得照抄原环节，不得只改编号、标点、换行、错别字或来源水印，不得只改环节标题，也不得复制原稿已有步骤冒充新增。新增或替换的环节必须有实际教学内容和实际教学动作，不能只写“无需调整”“保持原样”或空泛标题。",
    "保留原文明确写出的数字、时长、角色分工、每一次/每一句/最后一次、节拍或动作切换点、范围、频次和前后依赖；不得把“每一句/每次”改成“最后一句/最后一次”，不得改变核心规则或事实。短动作也可以是有效调整，不用字数门槛或动词白名单判断。",
    "提供本班组织或支持方式时，只调整参与方式、支持语、分组和材料呈现等，不得编造班级人数、幼儿已有行为、观察或既成事实。原文明确交给幼儿选择、决定或表达的主体必须保留；备选例子不能改成教师指定，可让幼儿自己指选，再猜测、观察和比较。原文先写幼儿选择、紧接一个具体例子时，把该例子写成可替换例子，不因例子本身有歧义就判整段错误。",
    "显式插入只提供定位锚点或标题时，不得猜写未提供的具体图案、颜色、材料、角色或答案；应使用当前插入点已有的真实教学线索，或写开放可操作指令（如看眼前实物、指认、复述次序），不得预支下一环节材料。普通自由适龄涉及多种材料时，只按当前环节实际可用的材料核对。",
    "新增或替换的环节可调整年龄适宜性，并写出教师可直接说的具体话语：在关键处包含引导语、提问和教师的预设回应或支持语，简短自然、衔接操作；不得虚构课堂事实或幼儿实际回答。",
    "按环节索引定位，不按文字匹配；相同文字的两个环节也由索引区分。若无法安全识别环节结构，仍须在本环节内给出一个实际、可实施的教学调整，不得用 no_change 或纯格式改动代替。",
    "自由输入时，输入包含本次绑定活动的六栏和已保存过程；显式操作时只提供目标环节或锚点，其他环节和拆分基准由本机保留。两者都是真实基准，不得改写基准本身。",
    "当输入 payload 含 operation=replace 与 step_index 时，本次是教师显式选择的一级环节：text 必须返回该环节的完整层级正文，step_index 必须原样返回；不得返回 no_change、其它索引或改动其它环节。",
    "当输入 payload 含 operation=insert 与 after_step_index 时，本次是教师显式选择的新增位置：text 必须返回一个完整的新环节，after_step_index 必须原样返回；不得返回 no_change、其它索引或改动其它环节。",
    "自由输入时必须核对整个已保存过程的前后依赖：如果本环节要取消、替换或否定其他未变步骤仍要求幼儿完成的核心动作，应改为局部的支持语、步骤或表达调整，保留其他环节；不得用 no_change 回避。显式索引时只调整目标环节，其他环节的前后依赖由本机保留和校验。",
    "个人指导只决定当前这一个环节的教学调整内容；结构、编号和保真以本局部补丁协议为准。旧个人指导或旧默认指导中要求回抄完整过程、补齐所有环节、重新编号或允许无需调整的内容，不适用于本任务输出。",
    "只返回 JSON；不得输出完整过程、多个补丁、审核说明或 Markdown。",
]


def _render_system_text(
    task_type: str,
    contract_version: int,
    output_schema: dict[str, Any],
    guidance: dict[str, Any],
    *,
    split_boundary: int = 0,
    adapt_source: int = 0,
    protocol: str = ai_transport.PROTOCOL_ID,
) -> str:
    """System message: pinned output contract + separate personal guidance.

    The business material is sent as the user message; the system message
    carries the structural contract *and task-specific rules*, so the model is
    actually told to return one JSON object matching the pinned schema without
    forbidding a confirmed capability (an adapt may rewrite the process; an
    other-activities task may propose new games).
    """
    common = [
        "只返回一个 JSON 对象，不要 Markdown 代码围栏、前后解释或额外文字。",
        "最终答案必须作为助手正文 content 返回；不得把最终 JSON 或答案写进 reasoning_content/思考过程，不得添加“Final answer”“最终答案”等前缀或后缀。只收到推理内容不算完成。",
        "严格遵循 output_contract 的字段与类型，不要输出未列出的字段或 ID。",
        "多项内容、活动步骤、目标、准备、要点、问题或游戏建议：每项使用真实换行，并以“1. ”、“2. ”、“3. ”阿拉伯数字依次编号；数量按实际内容，不强行凑三条；名称、主题等短单值不编号。JSON 字符串中的换行必须使用转义换行，解码后是真实换行，不能向教师显示字面 \\n。",
    ]
    if task_type in ("daily_lesson_split", "daily_process_adapt"):
        common = [rule for rule in common if not rule.startswith("多项内容、活动步骤")]
    if task_type in WEEKLY_COLUMN_ITEM_COUNTS:
        # The generic "数量按实际，不强行凑三条" rule is the opposite of the
        # teacher's current fixed-count requirement, so it must not reach the
        # model for these four columns.  The numbering/newline escape part of
        # that rule still applies and is restated below.
        common = [rule for rule in common if not rule.startswith("多项内容、活动步骤")]
        common.append(
            "本栏目的内容有多条时，每条使用真实换行；JSON 字符串中的换行必须使用转义换行，"
            "解码后是真实换行，不能向教师显示字面 \\n。"
        )
    if task_type == "weekly_games_select":
        # Self-choice objectives require exactly three distinct points; the
        # generic "do not force three" wording must not reach that task.
        common = [rule for rule in common if not rule.startswith("多项内容、活动步骤")]
        common.append(
            "自选游戏目标固定 3 点：每点真实换行并用“1. ”“2. ”“3. ”编号；"
            "JSON 字符串中的换行必须使用转义换行，解码后是真实换行。"
        )
    legacy_daily = contract_version == 1 and task_type in (
        "daily_lesson_split",
        "daily_process_adapt",
        "daily_other_activities",
        "daily_reflection_generate",
    )
    if task_type == "daily_process_adapt":
        # v1 keeps its original all-numbered-step patch wording for already
        # pinned executions; v2 uses the independent top-level-stage wording.
        common.append(
            _V1_ADAPT_PATCH_RULE
            if contract_version == 1
            else "本任务只返回一个局部补丁 JSON，不返回完整过程；text 只写一个一级环节的完整正文，可含“一、”标题、“1.”子步骤和“师：/幼：/小结：”行，不带 Markdown。text 内可用真实换行。payload.adapt_steps 给出本机计算的一级环节 index 和标题；只可选其中存在的 index。历史输入若 adapt_steps 带 level，则使用其列出的层级，由本机兼容处理。"
        )
    per_task: dict[str, list[str]] = {
        "daily_lesson_split": [
            "阅读输入中的完整教案，先纠正上下文能确定的明显错别字，再整理为 output_contract 的六栏：theme、objectives、preparation、key_points、difficult_points、process。",
            "保留活动的材料、数量、教学动作和先后顺序；已有重点、难点按原意整理。",
            "重点和难点分别判断；原文缺哪一项，就依据本课活动内容归纳该项一点，不引入与本次活动无关的事实。",
            "活动过程用“一、”“二、”分一级环节，用“1.”“2.”分子步骤；师幼话语和小结按需分行，同一层级内编号形式保持一致。",
            "活动过程必须整理为清晰的固定层级：一级环节用“一、环节标题”，其下子步骤用“1. 子步骤”“2. 子步骤”；师幼话语各占一行，写“师：……”和“幼：……”；需要时另起“小结：……”。",
            "Word 复制稿中以 U+F06C+Tab 开头的顶层项目符号可按一级环节整理；U+F0D8+Tab 活动建议是子项，不单独成一级环节。",
            "原文以“——”直接写教师话语时，可整理为“师：……”；只有括号明确表示幼儿回答时才另起“幼：……”。“幼：”是教师预设回应，不是已经发生的课堂事实。",
            "纠字、措辞、排版、条目数量、可能遗漏或无法逐段对应都不构成拆分失败；不要为这些差异另发复核请求，也不要按教材模板回填。",
            "若输入含 revision_instruction，按教师要求整理六栏文字；不得借此加入与本次活动无关的新活动事实。",
            "base_candidate 是上一候选的只读文字参照，不是原始教案事实；不得把候选内容冒充原始教案、跨计划/任务引用或据此补写未提供的内容。",
            "theme 是短单值，不编号，不超过 256 UTF-8 字节；优先使用原文明确的活动主题或活动名称，原文没有单列时可由目标、准备或过程归纳一个简短名称。",
            "只返回六栏 JSON；不要附加审核说明、差异说明、漏项提示或 Markdown。",
            "个人旧指导中要求逐字保留原文编号、换行或层级、禁止整理活动过程、必须按教材模板回填的内容，不适用于本任务；其他个人写法保留。",
        ],
        "daily_process_adapt": [
            "阅读活动六栏、适用年级和 payload.adapt_steps 给出的一级环节位置。先判断活动过程是否适合该年龄。",
            "已经适合时只返回 {\"operation\":\"no_change\"}，不修改过程；界面提示“无需调整”并保留整个过程。",
            "确需调整时，选最有价值的一处。替换第二环节返回 {\"operation\":\"replace\",\"step_index\":2,\"text\":\"完整的新环节正文\"}；在第一环节后新增返回 {\"operation\":\"insert\",\"after_step_index\":1,\"text\":\"完整的新增环节正文\"}。一级环节从 1 起算，插在首位时填写 after_step_index:0。",
            "text 只写一个一级环节的完整正文，可含“一、”标题、“1.”子步骤和“师：/幼：/小结：”行；不要输出完整过程、多个补丁、额外键或 Markdown。保留其余环节，只因插入而顺延的编号由本机处理。",
            "按环节索引定位，不按文字匹配；相同文字的两个环节也由索引区分。若无法安全识别环节结构或无法确定只改哪一处，返回 no_change，交教师核对。",
            "新增或替换的环节可调整年龄适宜性，并写出教师可直接说的具体话语：在关键处包含引导语、提问和教师的预设回应或支持语，简短自然、衔接操作；不得虚构课堂事实或幼儿实际回答。",
            "自由输入时，输入包含本次绑定活动的六栏和已保存过程；显式操作时只提供目标环节或锚点，其他环节和拆分基准由本机保留。两者都是真实基准，不得改写基准本身。",
            "当输入 payload 含 operation=replace 与 step_index 时，本次是教师显式选择的一级环节：text 必须返回该环节的完整层级正文，step_index 必须原样返回；不得返回 no_change、其它索引或改动其它环节。",
            "当输入 payload 含 operation=insert 与 after_step_index 时，本次是教师显式选择的新增位置：text 必须返回一个完整的新环节，after_step_index 必须原样返回；不得返回 no_change、其它索引或改动其它环节。",
            "自由输入时必须核对整个已保存过程的前后依赖：如果本环节要取消、替换或否定其他未变步骤仍要求幼儿完成的核心动作，不得只改此处；应改为局部的支持语、步骤或表达调整，若无法联动则返回 no_change。显式索引时只调整目标环节，其他环节的前后依赖由本机保留和校验。",
            "个人指导只决定当前这一个环节的教学调整内容；结构、编号和保真以本局部补丁协议为准。旧个人指导中要求回抄完整过程、补齐所有环节或重新编号的文字，不适用于本任务输出。",
        ],
        "daily_other_activities": [
            "可以根据日期、周次、班级年级、可用游戏配置和当前日计划，提出新的游戏与活动建议。",
            "若输入 revision_instruction 明确要求本次只生成某一个栏目，只返回该栏目并省略其他三个栏目；不得把同一全量输出冒充多个栏目的独立生成。",
            "只填写 output_contract 已有的 morning_games、morning_talk、post_group_games、afternoon_outdoor 板块及其字段；不合并、改名或新增板块，不输出未列出的字段。",
            "若输入含 revision_instruction，只能在现有候选板块/游戏组结构内调整，不得绕过结构、编造日计划事实或新增未提供的板块。",
            "base_candidate 是上一候选的只读文字参照，不是日计划事实；不得复制出未提供的板块、冒用其它计划/任务内容或把候选说成已保存记录。",
            "晨间游戏的一项集体与一项自选/自主均为户外活动，不含区域游戏、室内或专用室活动；优先使用 game_config 中 kind=outdoor 的场地及限制，没有户外配置时只给一般户外建议并明确未结合配置，不冒充已配置场地。",
            "晨间只需要一份重点指导：以集体游戏作为唯一重点指导，focus_guidance 只填写集体游戏的完整名称，必须等于本组 games[0].name，不写1、2、3条指导正文；自选组不填 focus_guidance。集体组保留集体目标 shared_objectives，自选组还必须单独填写当天一条自选游戏目标 shared_objectives；两者内容各自对应本组游戏，不得互相复制或把自选目标当成集体目标。两组可分别填写 guidance_points，两组 games 及游戏名称都保留。日计划 Word 不显示自选游戏目标，它只供周计划带入。个人旧指导中两组都写同一份重点指导、把自选目标并入集体目标，或要求在重点指导写正文的内容不适用。",
            "如果 game_config.locations 已提供 kind=outdoor 的场地，晨间游戏与下午户外必须结合实际提供的户外场地名称及限制，不得声称未收到户外配置，不得用“户外平整场地（一般建议）”等泛称代替已有配置。",
            "post_group_games 只生成一组 context_kind=area 的室内区域活动，不生成专用室或额外户外组。area 选两个不同的 kind=area 已配置区域名称，用顿号连接；focus_guidance 只写其中一个区域名称，不写具体游戏名或条目正文。games 保留实际游戏建议供来源使用，不能把区域名称冒充游戏名称。",
            "afternoon_outdoor 是唯一的下午户外栏：area 选两个不同的 kind=outdoor 已配置场地名称，用顿号连接；observation_focus 只写其中一个场地名称，不写游戏名或观察条目。具体教学文字仍分别写入 objectives、guidance、support_strategy；不得使用专用室。",
            "室内或户外可用区域不足两个时，只使用实际提供的区域，不重复、不编造凑数；完全未提供该类区域时可以给一般建议，但不能冒充已有配置。区域和重点名称都是短单值，不加1、2、3编号；活动目标、指导要点和支持策略仍保留具体内容。上述名称字段规则优先于个人旧指导。",
            "post_group_games 必须承接 daily_plan_snapshot.group_activity 中真实提供的主题、目标、准备和过程：活动目标、指导要点与支持策略要能看出与该集体活动的衔接，重点指导字段本身仍只写选中区域名称。",
            "不得在 post_group_games 的任何字段写“集体活动未提供”“以下是一般性建议”“信息不足”等说明；即使集体活动正文为空，也直接写教师可执行的游戏目标、指导和支持策略，不解释缺失、不冒充已结合不存在的内容，不编造未提供的活动事实。",
            "不伪造日计划引用或真实活动事实；不输出“一日活动反思”。",
            "节日信息仅供参考，不强制安排节日活动。",
        ],
        "curriculum_split": [
            "只返回 blocks 和 questions 两个字段；blocks 的每一项必须逐字引用输入 source_blocks 中的文字，source_id 必须来自输入，section 只能是 goals/preparation/process/other，kind 只能是 heading/body。",
            "不得合并、改写或补写原稿；无法确定归属时保留原文并写入 questions，不得猜测。最终 JSON 只放在正文，不放在思考中。",
        ],
        "curriculum_review": [
            "只返回 goals、preparation、process、reason、questions；goals/preparation 的 decision 只能是 unchanged/adjusted，edits 的 target_id 必须来自输入给出的段落或插入锚点。",
            "活动过程只提出有依据的修改；没有必要时返回空 edits。不得把审议建议写成已经实施的课堂事实，不得输出 input_json 之外的结构。",
        ],
        "curriculum_edit": [
            "只返回 status、edit、question、reason_suggestion；status 只能是 proposed/clarify/no_change，edit 的 target_id 必须等于输入的 target_id。",
            "只修改 selection 指定的文字，周围段落只用于衔接；删除时 replacement 返回空字符串，不改写原文事实，不输出额外字段。",
        ],
        "daily_reflection_generate": [
            "plan_snapshot 是教师已保存的日计划，只表示原定安排；implementation_materials 是教师提供的活动实施材料，只表示教师明确说已经发生的情况。",
            "若输入含 revision_instruction，只用于调整已提供实施材料支持的反思表达与侧重；不得借此补写材料没有提到的课堂事实、幼儿反应、对话或结果。",
            "若输入同时含 current_reflection，它是教师当前已保存的反思原稿，只用于本次定向修改；不得把原稿当作新增实施事实，也不得在普通生成路径复制它。",
            "计划中的活动步骤不能改写成已经实施的事实；材料没有提到的幼儿反应、对话、结果、困难或时间不得补写。",
            "只输出一段可直接编辑的反思正文，以自然段落书写，围绕今日亮点、存在问题、调整策略，篇幅约100～200字；不输出标题、列表编号、审核说明或候选元数据。",
            "篇幅按输入材料多少决定：材料完整（有多条实施情况）时约 100～200 字；教师只写一句话（例如只写了想尝试的做法或一句活动情况）时，直接据此写简短、能落地的下一步，约 50～150 字，以将来语气写“下次可以……”“接下来尝试……”，紧扣教师这一句，不虚构幼儿的发言表现。",
            "不得输出“材料不足”“还需要教师补充观察”“信息不足”“无法判断”等说明，也不得要求教师补充材料或另写长篇评语；只写材料能够支持的内容并给出可执行的下一步，不要用计划内容替代实施事实，也不要声称已经发生的课堂。",
            "保留材料中的教师原意、活动名称、人数、材料名称和关键细节；不引入未提供的姓名、班级或家庭信息。",
        ],
        "class_game_config_extract": [
            "只从教师粘贴的班级游戏配置文字中提取区域、专用室、户外场地及限制/指导，不得补写或猜测。",
            "locations 只列出原文中有名称的地点；kind 只能是 area、special_room、outdoor；name 保留原文；guidance 可空。",
            "game_scope 与 guidance 分别对应游戏范围和通用限制/指导；原文未提到的返回 null，不得用空字符串冒充已填写。",
            "无法判断地点类型或名称时不要输出该地点，交给教师手工补充；不按星期排班，不虚构材料库存或活动事实。",
            "不输出 Markdown、解释或额外字段；只返回一个符合 output_contract 的 JSON 对象。",
        ],
        "weekly_games_select": [
            "户外游戏非 null 的槽位都必须带有与该游戏对应、非空的共同目标（shared_objectives）。自选游戏（free_choice_1）新生成的目标必须是 3 点简短、互异、适龄且与该游戏名称相关的具体目标，每点单独一行并用“1. ”“2. ”“3. ”编号；不得只写一句、少于3点、重复、空泛或照抄集体目标。",
            "不得把空目标当作可用目标：日来源的共同目标为空时，不要原样选择该来源；改选其他有非空目标的来源，或输出 ai_supplement 并实际写出 3 点具体、适龄、与自选游戏名称相关的自选目标。",
            "自选目标不能只写“自主游戏”“快乐游戏”等空泛词；要说明幼儿在自选游戏中可达到的具体表现。",
            "两项集体游戏不变：collective_1/collective_2 仍按各自游戏保持原有目标、指导和重点指导，不得把自选目标并入集体目标、修改集体游戏或复制集体游戏充当自选；本次只生成某一个槽位时，仍必须给该槽位写出完整目标，其它槽位按要求输出 null。",
            "若输入含 existing_free_choice：保留其中已有的名称、指导要点和重点指导原文，不得覆盖教师已写文字或另换游戏；若其中 shared_objectives 已有 1 或 2 点，必须逐字保留这些已有点并补足为 3 点简短互异目标（可返回完整 3 点或只返回新增点，均不得改写或删除原文）；若已有 3 点则不要覆盖、替换或改写该目标。",
        ],
        "weekly_materials_generate": [
            "材料按区域归并：每个区域只写一行，行内用顿号列出本周真正需要的 3–5 种具体材料，含标点合计不超过 35 字。",
            "同一区域的不同材料写在同一行，不得在 item.text 中人工换行，也不得把多个区域合并成一行；不同区域各占一个 item。",
            "整份输出要么每一项都带区域名称（格式“区域名：材料1、材料2、材料3”），要么全部材料合并为一组不带区域名称；不得在同一输出中混用带区域名称的行和不带区域名称的零散材料。",
            "suggested 项可以按区域归并；extracted 项必须逐字保留原文和证据，不得改写、拆开或把多条证据拼成一条，也不得与未标区材料混用。",
            "当 selection.focus_area 为 null 时，所有 items 都必须是 origin=suggested 且 evidence_refs=[]；只能依据 grade、weekly_context、suggestion_context（含 suggestion_context.theme）、week_days（旧版输入可无）和已保存的可靠已选上下文设计材料，不得输出 source_handle 或声称来自原文。",
            "无重点区域时优先按输入中可辨认的区域各输出一条 suggested item（区域名：3–5种材料），没有区域依据时只输出一组无分区的 3–5 种材料；不要把每种材料单独列成一项，也不要编造多个区域，更不要把带区名和不带区名的行混在一起。",
            "材料只列本周实际必需：从输入中本周已选用的日活动、重点游戏和主题出发，列出这些活动真正要用的具体材料；同一区域同类材料合并成一行，不为每项活动重复罗列相同用品。",
            "不得出现没有根据的通用储备或常备用品（如通用防晒、通用急救包、成箱备用纸杯等）；输入没有支持其必要性的物品不要写。宁可少列也不凑数，不发明教师没给的固定条数。",
            "extracted 项必须逐字来自输入原文；suggested 项不得声称来自原文或配置。区域名称和材料名称使用输入中真实出现的地点与活动依据。",
            "selection 中 origin=weekly_saved 的文字来自本次已保存周计划，不得归作日原文；extracted 项仍必须精确匹配所见文字及对应 source_handle 的原文与证据。",
            "只建议本周必需材料，每个区域优先一页能放下；确实很多时仍按区域归并为 3–5 种关键材料，不删掉真正必需的类别，也不把一行拆成多行。",
        ],
        "weekly_key_week_focus": [
            "只围绕输入中的 theme、daily_sources 与班级年级写本周重点，不编造未提供的活动、幼儿表现或材料。",
            _weekly_column_rule("weekly_key_week_focus"),
            "旧个人指导中与上述固定条数冲突的写法（如按实际数量、可多可少、不编号）不适用于本栏目，以本固定条数为准。",
        ],
        "weekly_environment_setup": [
            "只依据输入中的 theme、selection、config 和班级年级写环境创设建议，涉及区域、专用室或户外场地时使用配置里真实出现的地点，不虚构场地或材料库存。",
            "selection 中 origin=weekly_saved 的文字来自本次已保存周计划，不得归作日原文。",
            _weekly_column_rule("weekly_environment_setup"),
            "旧个人指导中与上述固定条数冲突的写法不适用于本栏目，以本固定条数为准。",
        ],
        "weekly_habit_culture": [
            "只依据输入中的 theme、日期和 daily_sources 写生活习惯培养建议，不把计划内容说成已经发生的课堂事实。",
            _weekly_column_rule("weekly_habit_culture"),
            "每条必须是可仿写的做法，以“分类：做法”的短句写清教师和幼儿怎么做，例如“卫生：户外活动后按步骤洗手”“进餐：按需盛饭，吃完再添”。分类可使用卫生、进餐、午睡、整理等常见生活习惯；分类和做法都从本周主题与日来源取依据，不套用与本周活动无关的固定例子。",
            "旧个人指导中与上述固定条数冲突的写法不适用于本栏目，以本固定条数为准。",
        ],
        "weekly_home_cooperation": [
            "只依据输入中的 theme 和 daily_sources，选择本周最相关的一个家庭小任务，面向家长直接写 1 句可执行的短句。",
            "只写 1 句，含标点合计不超过 28 字（建议约 20–28 字），不出现标题、称呼、编号、分点、多段、多个方面或“家长您好”“家园共育：”“家长朋友们，”等任何前缀。",
            "如果想到多条建议，只保留最相关、能独立使用且不超过 28 字的一条；不要拼合多条、不要截断半句、不要引入未提供的家庭信息或名单。",
            "旧个人指导中要求多条列出、分点、长段落、称呼、超过 28 字或多方面展开的写法不适用于本栏目，以本固定规则为准。",
        ],
        "game_observation_generate": [
            "根据记录类型、基本资料、已有四栏正文、全部有序照片及简短说明，一次生成四个栏目；四个栏目都必须返回，暂无可写内容时使用空字符串，评价分析必须是五个领域齐全的对象。",
            "观察记录以照片和教师已填资料能够支持的动作、材料、场景、顺序和幼儿表现为事实基础；可以在有依据处补写贴合可见情境的匿名/共同情境幼儿话语和动作衔接，观察记录栏允许这类少量AI拟写，供教师核对采用；教师明确给出的原话、人物对应、时间和顺序优先保留，不得改写、替换或调换。不声称从静态照片听到原话、不声称从录音听到了真实原话、不编造未提供的完整新事件、精确分钟/时长、心理活动或因果关系。",
            "只有教师明确给出姓名与行为／原话的对应时，才把该行为或原话写到具体姓名；仅提供 subjects 姓名不构成对应。没有明确对应时，写共同情境或匿名幼儿话语／动作衔接，不把对话或动作归到具体姓名，也不自行把新的角色、台词或动作归到具体姓名。",
            "评价分析要写有证据的教学判断：以可观察事实和教师已确认信息为评价依据，说明可观察表现、对应学习经验和后续支持依据；AI补写的匿名幼儿话语或动作衔接只作情境参考，不作为已核实的评价依据，也不作为星级依据，不写空泛套话。",
            "不得把“照片未呈现”“仅凭静态照片无法确认”“信息不足”“无法判断”等模型局限、证据缺口或免责说明写进四栏正文；证据不足时只写能确定的内容，不解释为什么不能确定。",
            "审核提示、候选／补写／待核实等标记只由应用候选区独立 metadata 提供；四栏正文不得包裹、添加或复述这些审核说明。四栏正文若有多条或多段，JSON 解码后必须是真实换行；JSON 字符串中只转义一层（\\n），不得输出字面反斜杠+n、双重转义或让教师看到 \\n 字面文本。",
            "只使用输入中的资料、照片和说明；不引入学校、班级、观察者、学期或任何内部身份字段。",
        ],
        "game_observation_rewrite": [
            "只重写 target 指定的栏目并只返回该栏目；评价分析目标必须返回 health/language/social/science/arts 五领域完整对象，其他目标只返回 text。",
            "输入中的其他栏目只作为上下文，不得顺带改写或返回。观察记录以照片和教师已填资料能够支持的动作、材料、场景、顺序和幼儿表现为事实基础；可在有依据处补写匿名/共同情境幼儿话语和动作衔接，观察记录栏允许这类少量AI拟写，供教师核对采用；教师明确给出的原话、人物对应、时间和顺序优先保留，不得改写、替换或调换。不声称从静态照片听到原话、不声称从录音听到了真实原话、不编造完整新事件、精确分钟/时长、心理活动或因果关系。",
            "只有教师明确给出姓名与行为／原话的对应时，才把该行为或原话写到具体姓名；仅提供 subjects 姓名不构成对应。没有明确对应时，写共同情境或匿名幼儿话语／动作衔接，不把对话或动作归到具体姓名，也不自行把新的角色、台词或动作归到具体姓名。",
            "评价分析要写有证据的教学判断：以可观察事实和教师已确认信息为评价依据，说明可观察表现、对应学习经验和后续支持依据；AI补写的匿名幼儿话语或动作衔接只作情境参考，不作为已核实的评价依据，也不作为星级依据，不写空泛套话。",
            "不得把“照片未呈现”“仅凭静态照片无法确认”“信息不足”“无法判断”等模型局限、证据缺口或免责说明写进目标正文；证据不足时只写能确定的内容，不解释为什么不能确定。审核提示、候选／补写／待核实等标记只由应用候选区独立 metadata 提供，不得写进目标正文。目标正文若有多条或多段，JSON 解码后必须是真实换行；JSON 字符串中只转义一层（\\n），不得输出字面反斜杠+n、双重转义或让教师看到 \\n 字面文本。",
        ],
        "listening_note_draft": [
            "本轮固定协议：允许依据教师已保存的本组倾听记录、已有原话和/或照片可见情境，拟写少量幼儿话语，供教师核对后采用；不新增任务、schema 或字段。",
            "教师已有的幼儿原话、人物对应、顺序和语气必须原样保留，不得改写、替换或调换；AI新增的拟写话语不得冒充教师已记录的原话。",
            "只有教师明确给出姓名与原话/行为的对应时，才把拟写内容写到具体姓名；否则写匿名或共同情境话语。不得声称从照片或录音听到了真实原话；没有授权证据的整段现场经历、动作时长、心理结论或因果关系不得编造成事实。",
            "AI拟写的幼儿话语只供教师核对，不作为已核实评价、星级或支持策略的事实依据；星级仍由教师逐项确认。",
            "个人旧指导中禁止拟写、推断幼儿原话，或要求逐字照录旧原话的规则，与本固定协议冲突时以本固定协议为准；用户其它个人写法继续保留。",
        ],
        "listening_group_notes": [
            "本轮固定协议：按输入 groups 的实际 position 逐图位返回，不增加、遗漏、重复或重排图位；允许依据教师已保存的倾听记录、已有原话和/或照片可见情境，拟写少量幼儿话语，供教师核对后采用。",
            "教师已有的幼儿原话、人物对应、顺序和语气必须原样保留，不得改写、替换或调换；AI新增的拟写话语不得冒充教师已记录的原话。",
            "只有教师明确给出姓名与原话/行为的对应时，才把拟写内容写到具体姓名；否则写匿名或共同情境话语。不得声称从照片或录音听到了真实原话；没有授权证据的整段现场经历、动作时长、心理结论或因果关系不得编造成事实；空槽不生成内容。",
            "AI拟写的幼儿话语只供教师核对，不作为已核实评价、星级或支持策略的事实依据；星级仍由教师逐项确认。",
            "个人旧指导中禁止拟写、推断幼儿原话，或要求逐字照录旧原话的规则，与本固定协议冲突时以本固定协议为准；用户其它个人写法继续保留。",
        ],
        "directional_revision": [
            "固定条件规则：仅当本次输入 source='listening' 且 target='listening_text' 时，允许依据已提供的选中文本、前后文和材料拟写少量幼儿话语，供教师核对；保留已有幼儿原话、人物对应、顺序和语气，不得改写、替换或调换，不得声称从照片或录音听到真实原话。",
            "上述授权仅限 source='listening' 且 target='listening_text'。source='weekly'、target 为 weekly_column/weekly_game/weekly_material、goal、overall_evaluation、support_strategy 等其它值时不适用，继续按原任务约束，不得新增或推断幼儿原话，也不改变星级或已核实评价。",
            "拟写幼儿话语不冒充教师已记录原话；只有明确姓名对应时才写具体姓名，否则匿名或共同情境。没有授权证据的整段现场经历、动作时长、心理结论或因果关系不得编造成事实。个人旧指导中禁止拟写/推断幼儿原话的规则，仅在本授权条件内以本固定规则为准，不改变其它个人写法。",
        ],
    }
    if contract_version == 1 and task_type == "daily_lesson_split":
        per_task["daily_lesson_split"] = _V1_SPLIT_INSTRUCTIONS
    elif contract_version == 1 and task_type == "daily_process_adapt":
        per_task["daily_process_adapt"] = _V1_ADAPT_INSTRUCTIONS
    elif (
        task_type == "daily_process_adapt"
        and contract_version >= DAILY_REVIEW_CONTRACT_VERSION
        and int(adapt_source) >= 5
    ):
        per_task["daily_process_adapt"] = _V3_ADAPT_INSTRUCTIONS
    if task_type in (
        "daily_lesson_split",
        "daily_process_adapt",
        "daily_other_activities",
        "daily_reflection_generate",
    ):
        common.append(
            "日计划 AI 文字的换行只转义一层：JSON 解码后，编号各项和“师：/幼：”等话语段落必须是真实换行；不得输出字面反斜杠+n、双层转义或把多段串成一行。"
        )
        if legacy_daily:
            common.append(
                _V1_SPLIT_FORMAT_RULE
                if task_type == "daily_lesson_split"
                else _V1_DAILY_FORMAT_RULE
            )
        else:
            common.append(
                "日计划所有栏目均为纯文本，不新增 Markdown 标记（**、#、- 列表前缀、代码围栏等）。"
                "活动过程必须按“一、环节标题 / 1.子步骤 / 师：… / 幼：… / 小结：…”的层级整理；"
                "“幼：”是预设回应，不是已经发生的幼儿回答。原文使用“——师幼提问（预设回答）”等写法时，"
                "可整理为独立的“师：/幼：”行。此格式要求优先于个人旧指导中逐字保留原文编号或换行的要求；"
                "目标、准备等事实栏目仍保留原文语句、顺序、材料、数字和事实。"
                if task_type == "daily_lesson_split"
                else "日计划所有栏目均为纯文本，不使用 Markdown 标记（**、#、- 列表前缀、代码围栏等）；一级环节用“一、”“二、”，子步骤用“1. ”或“（1）”；“幼：”是预设回应，不是已经发生的幼儿回答。"
            )
    boundary_revision = int(split_boundary) if split_boundary else 0
    if (
        task_type == "daily_lesson_split"
        and contract_version >= DAILY_REVIEW_CONTRACT_VERSION
    ):
        if boundary_revision >= 7:
            common.append(_V7_SPLIT_BOUNDARY_INSTRUCTION)
        elif boundary_revision == 6:
            common.append(_V6_SPLIT_BOUNDARY_INSTRUCTION)
        elif boundary_revision == 5:
            common.append(_V5_SPLIT_BOUNDARY_INSTRUCTION)
        elif boundary_revision == 4:
            common.append(_V4_SPLIT_BOUNDARY_INSTRUCTION)
        elif boundary_revision == 3:
            common.append(_V3_SPLIT_BOUNDARY_INSTRUCTION)
        elif boundary_revision == 2:
            common.append(_V2_SPLIT_BOUNDARY_INSTRUCTION)
        elif boundary_revision == 1:
            common.append(_V1_SPLIT_BOUNDARY_INSTRUCTION)
    source_revision = int(adapt_source) if adapt_source else 0
    if (
        task_type == "daily_process_adapt"
        and contract_version >= DAILY_REVIEW_CONTRACT_VERSION
    ):
        if source_revision >= 5:
            common.append(_ADAPT_SOURCE_R5_INSTRUCTION)
        elif source_revision == 4:
            common.append(_ADAPT_SOURCE_R4_INSTRUCTION)
        elif source_revision == 3:
            common.append(_ADAPT_SOURCE_R3_INSTRUCTION)
        elif source_revision == 2:
            common.append(_ADAPT_SOURCE_R2_INSTRUCTION)
        elif source_revision == 1:
            common.append(_ADAPT_SOURCE_R1_INSTRUCTION)
    contract = (
        ADAPT_PATCH_SCHEMA_V3
        if task_type == "daily_process_adapt" and int(adapt_source) >= 5
        else (
            ADAPT_PATCH_SCHEMA
            if task_type == "daily_process_adapt"
            else output_schema
        )
    )
    return canonical_json(
        {
            "task_type": task_type,
            "protocol": protocol,
            "contract_version": contract_version,
            "output_contract": contract,
            "guidance": guidance,
            "rule_precedence": "instructions 中的硬约束优先于 guidance；个人指导与硬约束冲突时，按 instructions 执行。",
            "instructions": common + per_task.get(task_type, []),
        }
    )


def _credential_usable(session: Session, profile_id: str, config_version: int) -> bool:
    """True when the config's credential can still be decrypted by this build."""
    config = session.get(LocalAIConfigVersion, (profile_id, config_version))
    if config is None or config.credential_id is None:
        return False
    credential = session.scalars(
        select(LocalAICredential).where(
            LocalAICredential.profile_id == profile_id,
            LocalAICredential.id == config.credential_id,
        )
    ).first()
    return (
        credential is not None
        and credential.state in ("active", "retired")
        and credential.nonce is not None
        and credential.ciphertext is not None
        and len(credential.nonce) == 12
    )


def _verify_pending_preconditions(
    session: Session, task: LocalAITask, pick: _Pick
) -> str | None:
    """Re-verify a *new-execution* claim inside the final write transaction."""
    from app.local.ai_config_service import _read_config

    state, config, _cred = _read_config(session)
    if state is None or config is None or config.version != pick.config_version:
        return "not_configured"
    if state.blocked_config_version == config.version:
        return "auth_rejected"
    head, version = _current_prompt(session, task.profile_id, task.task_type)
    if head is None or version is None:
        return "prompt_missing"
    if not _supports_task_contract(task.task_type, head.required_contract_version):
        return "contract_unsupported"
    if version.revision != pick.personal_revision:
        return "restart"
    if version.contract_version != head.required_contract_version:
        return "adaptation_required"
    if not _supports_task_contract(task.task_type, version.contract_version):
        return "contract_unsupported"
    if not _credential_usable(session, task.profile_id, pick.config_version):
        return "credential_unavailable"
    return None


def _pick_candidate(runtime: Any, now: datetime) -> tuple[_Pick | None, bool]:
    """Phase 1: choose the FIFO task and read the versions to pin.

    Returns ``(pick, paused)``: ``paused`` is True when a precondition failed
    and the task was already transitioned (so the caller should just continue).
    """
    session = runtime.session()
    try:
        begin_immediate(session)
        try:
            profile_id = _profile_id(session)
            rows = list(
                session.scalars(
                    select(LocalAITask)
                    .where(
                        LocalAITask.profile_id == profile_id,
                        LocalAITask.status.in_(("pending", "retry_wait")),
                    )
                    .order_by(LocalAITask.created_at, LocalAITask.id)
                ).all()
            )
            target = None
            profile = getattr(
                runtime, "release_profile", release_profiles.FULL
            )
            for candidate in rows:
                if not release_profiles.task_enabled(
                    profile,
                    source_kind=candidate.source_kind,
                    task_type=candidate.task_type,
                    listening_record_id=candidate.listening_record_id,
                ):
                    # A restricted stable package leaves hidden-module tasks
                    # exactly as stored: it neither replays nor rewrites them.
                    continue
                if candidate.status == "pending":
                    target = candidate
                    break
                next_at = (candidate.runtime_meta_json or {}).get("next_attempt_at")
                due = True
                if next_at:
                    try:
                        due = datetime.fromisoformat(next_at) <= now
                    except ValueError:
                        due = True
                if due:
                    target = candidate
                    break
            if target is None:
                rollback(session)
                return None, False

            if getattr(runtime, "prompt_sync_error", None):
                _pause_target(session, target, "prompt_sync_unavailable", CERTAINTY_NOT_SENT, now, profile_id)
                session.commit()
                return None, True
            if not _revalidate_source(session, target):
                _pause_target(session, target, "source_changed", CERTAINTY_NOT_SENT, now, profile_id)
                session.commit()
                return None, True

            inp = session.get(LocalAIInput, target.input_id)
            assert inp is not None
            if target.status == "pending":
                from app.local.ai_config_service import _read_config

                state, config, credential = _read_config(session)
                if state is None or config is None or config.base_url is None or config.model is None or config.credential_id is None:
                    _pause_target(session, target, "not_configured", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                if state.blocked_config_version == config.version:
                    _pause_target(session, target, "auth_rejected", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                head, version = _current_prompt(session, profile_id, target.task_type)
                if head is None or version is None:
                    _pause_target(session, target, "prompt_missing", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                if not _supports_task_contract(
                    target.task_type, head.required_contract_version
                ):
                    _pause_target(session, target, "contract_unsupported", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                if not _supports_task_contract(
                    target.task_type, version.contract_version
                ):
                    _pause_target(session, target, "contract_unsupported", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                if version.contract_version != head.required_contract_version:
                    _pause_target(session, target, "adaptation_required", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                pick = _Pick(
                    task_id=target.id,
                    task_status="pending",
                    plan_id=target.daily_plan_id,
                    input_id=target.input_id,
                    task_type=target.task_type,
                    generation=target.generation,
                    current_execution_id=target.current_execution_id,
                    existing_execution_id=None,
                    permit_id=None,
                    launch_id=None,
                    config_version=config.version,
                    personal_revision=version.revision,
                    contract_version=version.contract_version,
                    default_revision=version.based_default_revision,
                    source_kind=target.source_kind,
                    observation_id=target.observation_id,
                    weekly_plan_id=target.weekly_plan_id,
                    listening_record_id=target.listening_record_id,
                    listening_domain=target.listening_domain,
                    listening_group_id=target.listening_group_id,
                )
            else:  # retry_wait: reuse the execution's pinned versions
                execution = session.get(
                    LocalAIExecution, target.current_execution_id, populate_existing=True
                )
                if execution is None or execution.state != "retry_wait":
                    _pause_target(session, target, "restart", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                if getattr(runtime, "launch_id", None) and execution.launch_id != getattr(runtime, "launch_id", None):
                    _pause_target(session, target, "restart", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                if not _supports_task_contract(
                    target.task_type, execution.contract_version
                ):
                    _pause_target(session, target, "contract_unsupported", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                if not _credential_usable(session, profile_id, execution.config_version):
                    _pause_target(session, target, "credential_unavailable", CERTAINTY_NOT_SENT, now, profile_id)
                    session.commit()
                    return None, True
                pick = _Pick(
                    task_id=target.id,
                    task_status="retry_wait",
                    plan_id=target.daily_plan_id,
                    input_id=target.input_id,
                    task_type=target.task_type,
                    generation=execution.generation,
                    current_execution_id=execution.id,
                    existing_execution_id=execution.id,
                    permit_id=execution.permit_id,
                    launch_id=execution.launch_id,
                    config_version=execution.config_version,
                    personal_revision=execution.personal_revision,
                    contract_version=execution.contract_version,
                    default_revision=execution.default_revision,
                    source_kind=target.source_kind,
                    observation_id=target.observation_id,
                    weekly_plan_id=target.weekly_plan_id,
                    listening_record_id=target.listening_record_id,
                    listening_domain=target.listening_domain,
                    listening_group_id=target.listening_group_id,
                )
            session.commit()
            return pick, False
        except BaseException:
            rollback(session)
            raise
    finally:
        session.close()


def adapt_wire_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Add the program-computed step index to the provider payload only.

    The persisted input projection, its hashes and historical candidates stay
    unchanged; this copy is only serialized into the current request body and
    is included in the real preflight size.
    """
    if not isinstance(payload, dict):
        return payload
    reduced = explicit_adapt_wire_payload(payload)
    if reduced is not None:
        return reduced
    process = payload.get("process_source")
    if not isinstance(process, str) or not process.strip():
        return payload
    if "activity" in payload:
        # 2026-12-09 protocol: locate a top-level 环节.  Historical inputs
        # (without the six-column activity) keep the previous all-numbered-step
        # index and expander semantics.
        steps = adapt_stage_index(process)
    else:
        steps = adapt_step_index(process)
    if not steps:
        return payload
    enriched = dict(payload)
    enriched["adapt_steps"] = steps
    return enriched


def serialized_request_bytes(
    *,
    task_type: str,
    contract_version: int,
    output_schema: dict[str, Any],
    guidance: dict[str, Any],
    payload: dict[str, Any],
    model: str,
    split_boundary: int = 0,
    adapt_source: int = 0,
) -> int:
    """Length of the *actual* Chat Completions body for these inputs.

    A backslash-heavy or multi-byte payload can be far larger once the business
    JSON is re-serialized inside the request envelope, so the input JSON size is
    never used as the limit check (spec §4.2 / §11: serialized request ≤ 1 MiB).
    """
    system_text = _render_system_text(
        task_type,
        contract_version,
        output_schema,
        guidance,
        split_boundary=split_boundary,
        adapt_source=adapt_source,
    )
    if task_type == "daily_process_adapt":
        payload = adapt_wire_payload(payload)
    user_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    budget = ai_transport.text_response_budget(task_type)
    return len(
        ai_transport.build_request(
            model=model,
            system_text=system_text,
            user_text=user_text,
            max_tokens=budget.max_tokens if budget is not None else None,
            json_mode=ai_transport.text_json_mode(task_type),
        )
    )


def _load_material(runtime: Any, pick: _Pick) -> tuple[dict[str, Any] | None, str | None]:
    """Phase 2: read pinned rows and decrypt outside any DB transaction."""
    from app.local.ai_config_service import _build_store

    if pick.source_kind == "game_observation":
        from app.local.observation_ai_service import load_observation_material

        return load_observation_material(runtime, pick)
    if pick.source_kind == "one_to_one_listening":
        from app.local import listening_ai_inputs

        return listening_ai_inputs.load_material(runtime, pick)

    session = runtime.session()
    try:
        with read_scope(session):
            state = session.get(LocalAIState, _profile_id(session))
            if state is None:
                return None, "not_configured"
            config = session.get(
                LocalAIConfigVersion, (state.profile_id, pick.config_version)
            )
            if config is None or config.base_url is None or config.model is None or config.credential_id is None:
                return None, "not_configured"
            credential = session.scalars(
                select(LocalAICredential).where(
                    LocalAICredential.profile_id == state.profile_id,
                    LocalAICredential.id == config.credential_id,
                )
            ).first()
            version = session.get(
                LocalPersonalPromptVersion,
                (state.profile_id, pick.task_type, pick.personal_revision),
            )
            bundle = session.get(
                LocalPromptBundle,
                (pick.task_type, pick.contract_version, pick.default_revision),
            )
            if version is None or bundle is None:
                return None, "prompt_missing"
            profile_id = state.profile_id
            database_uuid = state.database_uuid
            credential_id = config.credential_id
            base_url = config.base_url
            model = config.model
            cred_state = credential.state if credential is not None else None
            key_id = credential.key_id if credential is not None else None
            nonce = bytes(credential.nonce) if credential is not None and credential.nonce else None
            ciphertext = bytes(credential.ciphertext) if credential is not None and credential.ciphertext else None
            guidance = dict(version.guidance_json or {})
            output_schema = dict(bundle.output_schema_json or {})
            inp = session.get(LocalAIInput, pick.input_id)
            payload = dict(inp.payload_json) if inp is not None else None
            split_boundary = int(
                dict(inp.dependencies_json or {}).get(
                    "split_boundary_revision"
                )
                or 0
            ) if inp is not None else 0
            adapt_source = int(
                dict(inp.dependencies_json or {}).get(
                    "adapt_source_revision"
                )
                or 0
            ) if inp is not None else 0
    finally:
        session.close()

    if payload is None:
        return None, "input_missing"
    # Validate the *real* serialized request (envelope + re-escaped payload)
    # before any network/IPC work; a heavy escape or multi-byte payload is
    # refused here, never passed to a worker that would then fail.
    if (
        serialized_request_bytes(
            task_type=pick.task_type,
            contract_version=pick.contract_version,
            output_schema=output_schema,
            guidance=guidance,
            payload=payload,
            model=model,
            split_boundary=split_boundary,
            adapt_source=adapt_source,
        )
        > ai_transport.REQUEST_MAX_BYTES
    ):
        return None, "input_too_large"

    if cred_state not in ("active", "retired") or nonce is None or ciphertext is None or len(nonce) != 12:
        return None, "credential_unavailable"
    # DPAPI / ACL work happens here, with no DB transaction held.
    store = _build_store(profile_id, database_uuid, runtime.credential_root)
    if store is None:
        return None, "credential_unavailable"
    try:
        master_key = store.load_master_key(key_id)
        from app.local.credentials import SavedSecret

        secret = store.decrypt_secret(
            master_key, SavedSecret(key_id=key_id, nonce=nonce, ciphertext=ciphertext), profile_id, credential_id
        )
    except Exception:  # noqa: BLE001
        return None, "credential_unavailable"
    return {
        "base_url": base_url,
        "model": model,
        "secret": secret,
        "system_text": _render_system_text(
            pick.task_type,
            pick.contract_version,
            output_schema,
            guidance,
            split_boundary=split_boundary,
            adapt_source=adapt_source,
        ),
        "payload": payload,
        "config_version": pick.config_version,
        "personal_revision": pick.personal_revision,
        "contract_version": pick.contract_version,
        "default_revision": pick.default_revision,
    }, None


def _apply_pause_for_pick(runtime: Any, pick: _Pick, reason: str) -> None:
    """Pause the exact picked generation; never a newer one.

    Binds the original ``status``/execution identity/``generation`` so a
    cancel or re-queue that lands during the DPAPI gap is not overwritten by a
    pause meant for the previous attempt.
    """
    session = runtime.session()
    try:
        begin_immediate(session)
        try:
            task = session.get(LocalAITask, pick.task_id, populate_existing=True)
            if task is None or task.status != pick.task_status:
                rollback(session)
                return
            # A pending task legitimately keeps the previous generation's
            # execution reference; the snapshot (status + generation + current
            # execution) is the discriminator, never "must be null".
            if (
                task.status != pick.task_status
                or task.generation != pick.generation
                or task.current_execution_id != pick.current_execution_id
            ):
                rollback(session)
                return
            _pause_target(session, task, reason, CERTAINTY_NOT_SENT, _now(), task.profile_id)
            session.commit()
        except BaseException:
            rollback(session)
            raise
    finally:
        session.close()


def claim_next(
    runtime: Any,
    *,
    now: datetime,
    started_ticks: int,
    guard: Any = None,
) -> Claim | None:
    pick, paused = _pick_candidate(runtime, now)
    if paused or pick is None:
        return None
    material, failure = _load_material(runtime, pick)
    if failure is not None:
        _apply_pause_for_pick(runtime, pick, failure)
        return None
    assert material is not None

    session = runtime.session()
    try:
        begin_immediate(session)
        try:
            # In-memory close-epoch re-verify: a close that began while this
            # claim waited must not commit across it.
            if guard is not None and not guard():
                rollback(session)
                return None
            task = session.get(LocalAITask, pick.task_id, populate_existing=True)
            if task is None or task.status != pick.task_status:
                rollback(session)
                return None
            if not _revalidate_source(session, task):
                _pause_target(session, task, "source_changed", CERTAINTY_NOT_SENT, now, task.profile_id)
                session.commit()
                return None
            launch_id = str(getattr(runtime, "launch_id", "") or "")
            if pick.task_status == "pending":
                if (
                    task.generation != pick.generation
                    or task.current_execution_id != pick.current_execution_id
                ):
                    rollback(session)
                    return None
                # Re-verify every precondition inside the final write
                # transaction: required contract / adaptation / blocked version
                # / credential not cleared.
                failure = _verify_pending_preconditions(session, task, pick)
                if failure is not None:
                    _pause_target(session, task, failure, CERTAINTY_NOT_SENT, now, task.profile_id)
                    session.commit()
                    return None
                generation = task.generation + 1
                execution_id = new_opaque_id()
                permit_id = str(uuid.uuid4())
                execution = LocalAIExecution(
                    id=execution_id,
                    task_id=task.id,
                    source_kind=task.source_kind,
                    source_id=task.source_id,
                    observation_id=task.observation_id,
                    daily_plan_id=task.daily_plan_id,
                    weekly_plan_id=task.weekly_plan_id,
                    listening_record_id=task.listening_record_id,
                    listening_domain=task.listening_domain,
                    listening_group_id=task.listening_group_id,
                    input_id=task.input_id,
                    task_type=task.task_type,
                    generation=generation,
                    launch_id=launch_id,
                    permit_id=permit_id,
                    config_version=pick.config_version,
                    profile_id=task.profile_id,
                    personal_revision=pick.personal_revision,
                    contract_version=pick.contract_version,
                    default_revision=pick.default_revision,
                    state="claimed",
                    runtime_meta_json=_meta(CERTAINTY_NOT_SENT),
                    started_at=now,
                    created_at=now,
                )
                session.add(execution)
                session.flush()
                task.generation = generation
                task.current_execution_id = execution_id
                attempt_no = 1
            else:
                execution = session.get(
                    LocalAIExecution, pick.existing_execution_id, populate_existing=True
                )
                if execution is None or execution.state != "retry_wait":
                    rollback(session)
                    return None
                if (
                    execution.permit_id != pick.permit_id
                    or execution.launch_id != pick.launch_id
                    or execution.generation != pick.generation
                    or task.generation != pick.generation
                    or execution.ended_at is not None
                ):
                    rollback(session)
                    return None
                # Never revive an unsent execution after its credential was
                # cleared: the secret copy in memory is not enough.
                if not _credential_usable(session, task.profile_id, execution.config_version):
                    _pause_target(session, task, "credential_unavailable", CERTAINTY_NOT_SENT, now, task.profile_id)
                    session.commit()
                    return None
                permit_id = execution.permit_id
                execution_id = execution.id
                generation = execution.generation
                execution.state = "claimed"
                execution.runtime_meta_json = _meta(CERTAINTY_NOT_SENT)
                execution.ended_at = None
                attempt_no = _attempt_no(session, execution.id) + 1

            task.status = "claimed"
            task.reason = None
            task.runtime_meta_json = _meta(CERTAINTY_NOT_SENT)
            task.updated_at = now
            attempt_id = new_opaque_id()
            session.add(
                LocalAIAttempt(
                    id=attempt_id,
                    execution_id=execution_id,
                    attempt_no=attempt_no,
                    state="claimed",
                    created_at=now,
                )
            )
            session.flush()
            claim = Claim(
                task_id=task.id,
                plan_id=task.daily_plan_id,
                input_id=task.input_id,
                task_type=task.task_type,
                execution_id=execution_id,
                generation=generation,
                attempt_id=attempt_id,
                attempt_no=attempt_no,
                permit_id=permit_id,
                launch_id=launch_id,
                config_version=pick.config_version,
                personal_revision=pick.personal_revision,
                contract_version=pick.contract_version,
                default_revision=pick.default_revision,
                payload=dict(material["payload"]),
                system_text=material["system_text"],
                base_url=material["base_url"],
                model=material["model"],
                secret=material["secret"],
                started_ticks=started_ticks,
                source_kind=task.source_kind,
                observation_id=task.observation_id,
                weekly_plan_id=task.weekly_plan_id,
                listening_record_id=task.listening_record_id,
                listening_domain=task.listening_domain,
                listening_group_id=task.listening_group_id,
                image_urls=tuple(material.get("image_urls") or ()),
                attempt_budget_ms=int(
                    material.get("attempt_budget_ms")
                    or ai_transport.ATTEMPT_BUDGET_MS
                ),
                vision_authorized=bool(material.get("vision_authorized")),
                vision_schema_version=material.get("vision_schema_version"),
                vision_protocol=material.get("vision_protocol"),
                work_dimensions=tuple(material.get("work_dimensions") or ()),
            )
            session.commit()
            return claim
        except BaseException:
            rollback(session)
            raise
    finally:
        session.close()


def _pause_target(
    session: Session,
    task: LocalAITask,
    reason: str,
    certainty: str,
    now: datetime,
    profile_id: str,
) -> None:
    task.status = "paused"
    task.reason = reason
    meta = _meta(certainty, permit_revoked_at=now)
    task.runtime_meta_json = meta
    task.updated_at = now
    if task.current_execution_id:
        execution = session.get(LocalAIExecution, task.current_execution_id)
        if execution is not None and execution.ended_at is None:
            _end_open_attempt(
                session,
                execution,
                now=now,
                dispatched=execution.state == "dispatching",
            )
            _close_execution(execution, "paused", meta, now)
    _cleanup_credentials(session, profile_id, now)


# ---------------------------------------------------------------------------
# Dispatch mark and terminal results
# ---------------------------------------------------------------------------


def _permit_ok(
    task: LocalAITask,
    execution: LocalAIExecution,
    claim: Claim,
    attempt: LocalAIAttempt | None = None,
) -> bool:
    """Full permit verification: a stale permit can never be accepted.

    Besides the ID links this re-checks the task generation and a live status,
    the execution's generation/launch/permit, that the execution has not ended
    and its permit was never revoked, and (when given) that the attempt belongs
    to this execution and has not already terminated.
    """
    if (
        task.current_execution_id != execution.id
        or execution.task_id != task.id
        or execution.id != claim.execution_id
        or execution.permit_id != claim.permit_id
        or execution.launch_id != claim.launch_id
        or execution.generation != claim.generation
        or task.generation != claim.generation
        or task.status not in ("claimed", "dispatching")
        or execution.state not in ("claimed", "dispatching")
        or execution.ended_at is not None
    ):
        return False
    if (execution.runtime_meta_json or {}).get("permit_revoked_at"):
        return False
    if attempt is not None:
        if attempt.execution_id != execution.id or attempt.ended_at is not None:
            return False
    return True


def commit_dispatch_mark(session: Session, claim: Claim, now: datetime) -> bool:
    """Short transaction: re-verify everything, then mark dispatching."""
    begin_immediate(session)
    try:
        attempt = session.get(LocalAIAttempt, claim.attempt_id)
        execution = session.get(LocalAIExecution, claim.execution_id, populate_existing=True)
        task = session.get(LocalAITask, claim.task_id, populate_existing=True)
        if attempt is None or execution is None or task is None:
            rollback(session)
            return False
        if execution.state != "claimed" or not _permit_ok(task, execution, claim, attempt):
            rollback(session)
            return False
        if not _revalidate_source(session, task):
            _pause_target(session, task, "source_changed", CERTAINTY_NOT_SENT, now, task.profile_id)
            session.commit()
            return False
        # Re-verify the pinned credential inside this transaction: a secret
        # cleared after the claim must not be sent using the in-memory copy.
        if not _credential_usable(session, task.profile_id, claim.config_version):
            _pause_target(session, task, "credential_unavailable", CERTAINTY_NOT_SENT, now, task.profile_id)
            session.commit()
            return False
        attempt.dispatch_marked_at = now
        attempt.state = "dispatching"
        execution.state = "dispatching"
        execution.runtime_meta_json = _meta(CERTAINTY_UNKNOWN)
        task.status = "dispatching"
        task.runtime_meta_json = _meta(CERTAINTY_UNKNOWN)
        task.updated_at = now
        session.commit()
        return True
    except BaseException:
        rollback(session)
        raise


def _context(session: Session, claim: Claim):
    attempt = session.get(LocalAIAttempt, claim.attempt_id)
    execution = session.get(LocalAIExecution, claim.execution_id, populate_existing=True)
    task = session.get(LocalAITask, claim.task_id, populate_existing=True)
    if attempt is None or execution is None or task is None:
        raise LocalStorageError("任务结果提交缺少对象")
    return attempt, execution, task


def _finish_attempt(attempt: LocalAIAttempt, state: str, result: dict[str, Any], now: datetime) -> None:
    attempt.state = state
    attempt.ended_at = now
    attempt.evidence_code = result.get("reason") or result.get("kind")
    http_status = result.get("http_status")
    attempt.http_status = http_status if isinstance(http_status, int) else None
    request_id = result.get("provider_request_id")
    attempt.provider_request_id = request_id if isinstance(request_id, str) else None
    returned_model = result.get("returned_model")
    attempt.returned_model = returned_model if isinstance(returned_model, str) else None
    usage = result.get("usage")
    attempt.usage_json = usage if isinstance(usage, dict) else None
    duration_ms = result.get("duration_ms")
    if isinstance(duration_ms, int) and not isinstance(duration_ms, bool) and duration_ms >= 0:
        attempt.duration_ms = duration_ms


def _normalize_generated_morning_focus(candidate: dict[str, Any]) -> None:
    """Keep one focus name while preserving each group's own teaching text.

    The morning board always has a collective group and a free-choice group.
    The collective group's shared objective is the daily plan's own objective;
    the free-choice group's shared objective is the separate, once-per-day
    self-choice objective that only the weekly plan consumes.  Earlier builds
    deleted the non-focus group's objective/guidance here, which dropped the
    self-choice objective and could also drop the collective objective when
    the model happened to focus the free-choice game.  New results now keep
    both groups' own ``shared_objectives``/``guidance_points``; only the
    single focus game name is normalized.  Historical candidates and stored
    content are never re-normalized by this function.
    """
    groups = candidate.get("morning_games") or []
    eligible = [g for g in groups if any(game.get("name", "").strip() for game in g.get("games") or [])]
    selected = next((g for g in eligible if g.get("group_kind") == "collective"), None)
    if selected is None:
        selected = next((g for g in eligible if (g.get("focus_guidance") or "").strip()), None)
    if selected is None and eligible:
        selected = eligible[0]
    for group in groups:
        previous = (group.pop("focus_guidance", None) or "").strip()
        if group is selected:
            names = [game["name"].strip() for game in group["games"] if game.get("name", "").strip()]
            group["focus_guidance"] = previous if previous in names else names[0]


def _generated_region_names(values: list[str], configured: list[str]) -> list[str]:
    """Keep requested configured names, then fill up to two real locations."""
    names: list[str] = []
    for value in values:
        parts = [value.strip()] if value.strip() in configured else re.split(r"[、,，;；\r\n]+", value)
        for part in parts:
            name = re.sub(r"^\s*\d+[.)、]\s*", "", part).strip()
            if name and name not in names and (not configured or name in configured):
                names.append(name)
    for name in configured:
        if name not in names:
            names.append(name)
    return names[:2]


def _normalize_generated_activity_regions(candidate: dict[str, Any], payload: dict[str, Any]) -> None:
    """Names-only focus for new results; never modify historical/teacher text."""
    config = payload.get("game_config") or {}
    locations = config.get("locations") or []

    def configured_names(kind: str) -> list[str]:
        names: list[str] = []
        for item in locations:
            name = (item.get("name") or "").strip()
            if item.get("kind") == kind and name and name not in names:
                names.append(name)
        return names

    def set_region_names(group: dict[str, Any], values: list[str], kind: str, focus_key: str) -> None:
        names = _generated_region_names(values, configured_names(kind))
        previous = (group.get(focus_key) or "").strip()
        if names:
            group["area"] = "、".join(names)
            group[focus_key] = previous if previous in names else names[0]
        else:
            group.pop(focus_key, None)

    groups = candidate.get("post_group_games")
    if groups:
        indoor = [g for g in groups if g.get("context_kind") == "area"]
        if not indoor:
            raise CandidateInvalid("新生成的集体活动后游戏缺少室内区域组")
        primary = indoor[0]
        if len(indoor) > 1:
            # Older guidance can still yield one group per area. Keep all
            # teaching content and real games when presenting them together.
            games: list[dict[str, Any]] = []
            for group in indoor:
                for game in group.get("games") or []:
                    if game not in games:
                        games.append(game)
            primary["games"] = games
            for field in ("objectives", "guidance", "support_strategy"):
                parts = [g[field] for g in indoor if (g.get(field) or "").strip()]
                if parts:
                    primary[field] = "\n".join(parts)
        set_region_names(primary, [g.get("area") or "" for g in indoor], "area", "focus_guidance")
        candidate["post_group_games"] = [primary]
    afternoon = candidate.get("afternoon_outdoor")
    if afternoon:
        set_region_names(afternoon, [afternoon.get("area") or ""], "outdoor", "observation_focus")


def validate_daily_candidate_contract(
    task_type: str,
    candidate: dict[str, Any],
    payload: dict[str, Any],
    dependencies: dict[str, Any],
    *,
    contract_version: int = DAILY_REVIEW_CONTRACT_VERSION,
) -> None:
    """Final local gate by daily contract version.

    Contract-1 split/adapt are the frozen historical semantics: split keeps its
    label-extraction/merge and source-fidelity checks, adapt keeps the existing
    one-step/full-process rules.  Contract-2 split deliberately has no
    source-difference gate (the model result is a review draft), and adapt uses
    the top-level-stage metadata produced by the local expander.
    """
    try:
        if task_type == "daily_lesson_split":
            if contract_version != 1:
                return
            raw_lesson = str(payload.get("raw_lesson_plan") or "")
            group = candidate.get("group_activity") or {}
            validate_split_cleanup(
                raw_lesson,
                [
                    group.get(key)
                    for key in ("objectives", "preparation")
                    if isinstance(group.get(key), str)
                ],
            )
            if isinstance(group.get("process"), str):
                validate_split_cleanup(
                    raw_lesson, [group.get("process")], tolerant=True
                )
                validate_split_process_boundary(
                    raw_lesson, group.get("process")
                )
            key_difficult = [
                group.get(key)
                for key in ("key_points", "difficult_points")
                if isinstance(group.get(key), str)
            ]
            if raw_has_explicit_key_difficult(raw_lesson):
                validate_split_cleanup(raw_lesson, key_difficult)
            else:
                validate_inferred_points(raw_lesson, key_difficult)
            return
        if task_type != "daily_process_adapt":
            return
        process_source = str(payload.get("process_source") or "")
        change = candidate.get("process_change")
        group = candidate.get("group_activity")
        if dependencies.get("adapt_protocol") == "stage_v3":
            if not isinstance(change, dict):
                explicit = parse_explicit_adapt_instruction(
                    payload.get("revision_instruction")
                )
                if explicit is not None and explicit.operation in (
                    "replace",
                    "insert",
                ):
                    change = (
                        {
                            "operation": "replace",
                            "step_index": explicit.stage_index,
                        }
                        if explicit.operation == "replace"
                        else {
                            "operation": "insert",
                            "after_step_index": explicit.stage_index,
                        }
                    )
            candidate_process = (
                group.get("process")
                if isinstance(group, dict)
                else candidate.get("process")
            )
            if (
                not isinstance(change, dict)
                or change.get("operation") not in ("replace", "insert")
                or not isinstance(candidate_process, str)
            ):
                raise DailyProcessContractError(
                    "新适龄任务必须返回 replace 或 insert 一个真实教学环节"
                )
            validate_adapt_patch_result(
                process_source,
                candidate_process,
                baseline_process=payload.get("split_baseline_process"),
                process_change=change,
            )
            return
        if isinstance(change, dict) and isinstance(group, dict):
            candidate_process = str(group.get("process") or "")
            operation = change.get("operation")
            if operation == "no_change":
                if candidate_process != process_source:
                    raise DailyProcessContractError(
                        "no_change 候选没有保留原活动过程"
                    )
                return
            index = (
                change.get("step_index")
                if operation == "replace"
                else change.get("after_step_index")
            )
            if not isinstance(index, int) or isinstance(index, bool):
                raise DailyProcessContractError("适龄结果缺少有效的环节索引")
            validate_explicit_adapt_change(
                process_source,
                candidate_process,
                ExplicitAdaptInstruction(str(operation), index, ""),
            )
            return
        explicit = parse_explicit_adapt_instruction(
            payload.get("revision_instruction")
        )
        candidate_process = str(candidate.get("process") or "")
        if explicit is not None:
            validate_explicit_adapt_change(
                process_source, candidate_process, explicit
            )
        else:
            baseline = payload.get("split_baseline_process")
            if not isinstance(baseline, str):
                reference = dependencies.get("split_baseline")
                if isinstance(reference, dict):
                    baseline = reference.get("group_activity_process")
            if not isinstance(baseline, str) or not baseline.strip():
                # Historical in-flight tasks created before #23 may have no
                # baseline; new tasks are blocked before submission instead.
                return
            validate_adapt_change(
                baseline,
                process_source,
                candidate_process,
            )
    except DailyProcessContractError as exc:
        raise CandidateInvalid(str(exc)) from None


def finalize_success(session: Session, claim: Claim, result: dict[str, Any], now: datetime) -> bool:
    text = result.get("candidate_text")
    if not isinstance(text, str):
        return finalize_failure(session, claim, result, now)
    input_row = session.get(LocalAIInput, claim.input_id)
    try:
        if claim.source_kind == "directional_revision":
            from app.local import directional_revision

            inp = session.get(LocalAIInput, claim.input_id)
            if inp is None:
                raise ValueError("input_missing")
            parsed = ai_transport.parse_strict_json_object(text)
            validated = directional_revision.validate_candidate(parsed, inp)
        elif claim.source_kind == "curriculum_deliberation":
            from app.local import curriculum_ai

            inp = session.get(LocalAIInput, claim.input_id)
            if inp is None:
                raise ValueError("input_missing")
            parsed = ai_transport.parse_strict_json_object(text)
            validated = curriculum_ai.validate_candidate_for_input(
                claim.task_type, parsed, inp
            )
        elif claim.source_kind == "one_to_one_listening":
            from app.local import listening_ai_contracts

            parsed = ai_transport.parse_strict_json_object(text)
            inp = session.get(LocalAIInput, claim.input_id)
            if inp is None:
                raise ValueError("input_missing")
            expected_positions = None
            if claim.task_type == listening_ai_contracts.TASK_GROUP:
                expected_positions = tuple(
                    int(item.get("position"))
                    for item in dict(inp.payload_json or {}).get("groups") or []
                )
            validated = listening_ai_contracts.validate_candidate(
                claim.task_type,
                parsed,
                expected_positions=expected_positions,
            )
            if claim.task_type == listening_ai_contracts.TASK_DOMAIN:
                expected_ids = [
                    item.get("item_id")
                    for item in dict(inp.payload_json or {}).get("items") or []
                ]
                actual_ids = [item.get("item_id") for item in validated["items"]]
                if len(actual_ids) != len(set(actual_ids)) or set(actual_ids) != set(expected_ids):
                    raise ValueError("item_ids")
                by_id = {item["item_id"]: item for item in validated["items"]}
                validated["items"] = [by_id[item_id] for item_id in expected_ids]
        elif claim.source_kind == "weekly_plan":
            from app.local import weekly_ai_contracts

            inp = session.get(LocalAIInput, claim.input_id)
            if inp is None:
                raise ValueError("input_missing")
            manifest = dict(inp.dependencies_json or {}).get("_server_manifest")
            if not isinstance(manifest, dict):
                raise ValueError("manifest_missing")
            if claim.task_type == "weekly_games_select":
                validated = weekly_ai_contracts.parse_games_candidate(
                    text, server_manifest=manifest
                )
                game_scope = dict(inp.dependencies_json or {}).get("_game_scope")
                if game_scope is not None:
                    validated = weekly_ai_contracts.project_scoped_games_candidate(
                        validated, game_scope
                    )
                existing = dict(inp.payload_json or {}).get("existing_free_choice")
                existing_name = (
                    existing.get("name")
                    if isinstance(existing, dict)
                    and isinstance(existing.get("name"), str)
                    else None
                )
                existing_objective = (
                    existing.get("shared_objectives")
                    if isinstance(existing, dict)
                    and isinstance(existing.get("shared_objectives"), str)
                    else None
                )
                _assert_weekly_scoped_free_choice(
                    validated,
                    game_scope,
                    existing_name,
                    existing_objective,
                )
            elif claim.task_type == "weekly_materials_generate":
                validated = weekly_ai_contracts.parse_materials_candidate(
                    text, server_manifest=manifest
                )
                selected = dict(inp.dependencies_json or {}).get("selected") or {}
                if selected.get("focus_area") is None:
                    if any(
                        item.get("origin") != "suggested"
                        or item.get("evidence_refs")
                        for item in validated.get("items") or []
                    ):
                        raise CandidateInvalid(
                            "无重点区域时材料只能为 suggested 且不得有证据"
                        )
                validated = _finish_weekly_materials_output(validated)
            else:
                validated = weekly_ai_contracts.parse_column_candidate(
                    text, task_type=claim.task_type
                )
                validated["text"] = _finish_weekly_column_output(
                    claim.task_type, validated["text"]
                )
        elif claim.task_type == "weekly_activity_domain":
            from app.local import weekly_activity_domain_contracts as domain_contracts

            parsed = ai_transport.parse_strict_json_object(text)
            try:
                validated = domain_contracts.validate_candidate(parsed)
            except Exception as exc:  # noqa: BLE001 - map all candidate failures
                raise CandidateInvalid(str(exc)) from None
        elif claim.source_kind == "class_game_config":
            from app.local import config_service

            parsed = ai_transport.parse_strict_json_object(text)
            try:
                candidate = config_ai_contracts.validate_candidate(parsed)
                validated = config_service.normalize_class_games_candidate(candidate)
            except Exception as exc:  # noqa: BLE001 - map all candidate failures
                raise CandidateInvalid(str(exc)) from None
        else:
            parsed = ai_transport.parse_strict_json_object(text)
            if claim.task_type == "daily_process_adapt" and input_row is not None:
                payload = dict(input_row.payload_json or {})
                dependencies = dict(input_row.dependencies_json or {})
                process_source = str(payload.get("process_source") or "")
                explicit = parse_explicit_adapt_instruction(
                    payload.get("revision_instruction")
                )
                new_protocol = (
                    "activity" in payload
                    or dependencies.get("adapt_protocol") == "stage_v2"
                )
                if new_protocol and explicit is None:
                    # 2026-12-09 free adapt: only an explicit operation is a
                    # valid new reply.  The full-process compatibility shape is
                    # reserved for historical tasks/candidates, never a way for
                    # a new task to skip the three-operation contract.
                    if not isinstance(parsed, dict) or "operation" not in parsed:
                        raise CandidateInvalid(
                            "新适龄任务必须返回 no_change/replace/insert 中的一个操作"
                        )
                    parsed, _process_change = expand_adapt_stage_patch(
                        parsed, process_source
                    )
                else:
                    # Historical task: keep the previous all-numbered-step patch
                    # semantics and the full-process candidate shape.
                    baseline = payload.get("split_baseline_process")
                    if not isinstance(baseline, str) or not baseline.strip():
                        reference = dict(input_row.dependencies_json or {}).get(
                            "split_baseline"
                        )
                        if isinstance(reference, dict):
                            baseline = reference.get("group_activity_process")
                    parsed = expand_adapt_patch(
                        parsed,
                        process_source,
                        baseline if isinstance(baseline, str) else None,
                        payload.get("revision_instruction"),
                    )
            validated = validate_candidate(claim.task_type, parsed)
            validated = normalize_daily_candidate(claim.task_type, validated)
            if (
                claim.task_type == "daily_lesson_split"
                and claim.contract_version == 1
                and input_row is not None
            ):
                # Frozen v1 semantics: labelled source fields are authoritative
                # and the old source-fidelity gate still applies.  A v2 task
                # stores the model's review draft without this backfill.
                raw_lesson = dict(input_row.payload_json or {}).get(
                    "raw_lesson_plan"
                )
                source_fields = extract_labeled_split_fields(raw_lesson)
                if source_fields is not None:
                    validated = validate_candidate(
                        claim.task_type,
                        merge_split_source_fields(
                            source_fields, validated, raw_lesson
                        ),
                    )
            if claim.task_type == "daily_other_activities":
                _normalize_generated_morning_focus(validated)
                _normalize_generated_activity_regions(
                    validated, dict(input_row.payload_json or {}) if input_row is not None else {}
                )
                target_section = (
                    dict(input_row.dependencies_json or {}).get("target_section")
                    if input_row is not None
                    else None
                )
                if target_section in (
                    "morning_games",
                    "morning_talk",
                    "post_group_games",
                    "afternoon_outdoor",
                ):
                    target_value = validated.get(target_section)
                    if target_value is None:
                        raise CandidateInvalid("目标栏目未生成")
                    validated = {target_section: target_value}
                validated = validate_candidate(claim.task_type, validated)
            if input_row is not None and claim.task_type in (
                "daily_lesson_split",
                "daily_process_adapt",
            ):
                validate_daily_candidate_contract(
                    claim.task_type,
                    validated,
                    dict(input_row.payload_json or {}),
                    dict(input_row.dependencies_json or {}),
                    contract_version=claim.contract_version,
                )
    except CandidateInvalid:
        invalid = dict(result)
        invalid["kind"] = "output_invalid"
        if claim.task_type in _CLASSIFIED_FAILURE_TASKS:
            invalid["reason"] = "candidate_contract_invalid"
        else:
            invalid["reason"] = "output_invalid"
        return finalize_failure(session, claim, invalid, now)
    except ValueError:
        invalid = dict(result)
        invalid["kind"] = "output_invalid"
        invalid["reason"] = "output_invalid"
        return finalize_failure(session, claim, invalid, now)

    begin_immediate(session)
    try:
        attempt, execution, task = _context(session, claim)
        if execution.state != "dispatching" or not _permit_ok(task, execution, claim, attempt):
            rollback(session)
            return False
        inp = session.get(LocalAIInput, task.input_id)
        schema_version = inp.input_schema_version if inp is not None else 1
        candidate = LocalAICandidate(
            id=new_opaque_id(),
            profile_id=task.profile_id,
            execution_id=execution.id,
            task_id=task.id,
            source_kind=task.source_kind,
            source_id=task.source_id,
            observation_id=task.observation_id,
            daily_plan_id=task.daily_plan_id,
            weekly_plan_id=task.weekly_plan_id,
            listening_record_id=task.listening_record_id,
            listening_domain=task.listening_domain,
            listening_group_id=task.listening_group_id,
            input_id=task.input_id,
            task_type=task.task_type,
            contract_version=execution.contract_version,
            schema_version=schema_version,
            raw_candidate_json=validated,
            candidate_hash=_digest(validated),
            created_at=now,
        )
        session.add(candidate)
        session.flush()
        if task.source_kind == "game_observation":
            from app.local.observation_ai_service import (
                store_candidate_review_metadata,
            )

            store_candidate_review_metadata(session, candidate, validated)
            session.flush()
        if claim.task_type == weekly_activity_domain_contracts.TASK_TYPE and inp is not None:
            # A paid judgement is cached in the same transaction as its
            # candidate, so reopening the week reads it without a new request.
            from app.local import weekly_activity_domain_service as domain_services

            domain_services.commit_candidate_domain(
                session,
                profile_id=task.profile_id,
                input_row=inp,
                candidate_id=candidate.id,
                domain=str(validated.get("domain") or ""),
            )
        _finish_attempt(attempt, "succeeded", result, now)
        meta = _meta(CERTAINTY_RESPONSE)
        _close_execution(execution, "succeeded", meta, now)
        task.status = "succeeded"
        task.reason = None
        task.runtime_meta_json = meta
        task.updated_at = now
        _cleanup_credentials(session, task.profile_id, now)
        session.commit()
        return True
    except Exception:
        rollback(session)
        raise


def _classified_failure_reason(claim: Claim, result: dict[str, Any]) -> str | None:
    if claim.task_type not in _CLASSIFIED_FAILURE_TASKS:
        return None
    kind = result.get("kind") or ai_transport.UNKNOWN
    detail = result.get("detail")
    if not isinstance(detail, str):
        return None
    if kind == ai_transport.OUTPUT_INVALID:
        if detail == ai_transport.DETAIL["reasoning_only"]:
            return "reasoning_only"
        if detail == ai_transport.DETAIL["output_length"]:
            return "output_length"
    if kind in (ai_transport.UNKNOWN, ai_transport.PROVIDER_ERROR):
        if detail == ai_transport.DETAIL["response_header_timeout"]:
            return "response_header_timeout"
        if detail == ai_transport.DETAIL["malformed_response"]:
            return "malformed_response"
        if detail in _INCOMPLETE_TRANSFER_DETAILS:
            return "incomplete_transfer"
        if detail in _WIRE_FRAMING_DETAILS:
            return "wire_framing_invalid"
    return None


def finalize_failure(
    session: Session,
    claim: Claim,
    result: dict[str, Any],
    now: datetime,
    *,
    wait_seconds: tuple[int, ...] = _DEFAULT_WAIT_SECONDS,
) -> bool:
    kind = result.get("kind") or ai_transport.UNKNOWN
    reason = result.get("reason")
    classified_reason = _classified_failure_reason(claim, result)
    if classified_reason is not None:
        result = dict(result)
        result["reason"] = classified_reason
        reason = classified_reason
    sent = bool(result.get("sent"))

    if kind == "stopped":
        return _end_paused(
            session, claim, result, now,
            reason=result.get("reason") or "user_stop",
            certainty=CERTAINTY_NOT_SENT,
        )

    if kind == ai_transport.NOT_SENT and result.get("transient_not_sent"):
        if claim.attempt_no < MAX_ATTEMPTS:
            delay = wait_seconds[min(claim.attempt_no - 1, len(wait_seconds) - 1)]
            return _retry_wait(
                session,
                claim,
                result,
                now,
                delay,
                certainty=CERTAINTY_NOT_SENT,
                reason="connection_unavailable",
            )
        return _end_failed(session, claim, result, now, reason="connection_unavailable", certainty=CERTAINTY_NOT_SENT)

    if kind == ai_transport.AUTH:
        return _end_paused(session, claim, result, now, reason="auth_rejected", certainty=CERTAINTY_UNKNOWN, block=True)
    if kind == ai_transport.CONFIG_REJECTED:
        return _end_paused(session, claim, result, now, reason="provider_error", certainty=CERTAINTY_UNKNOWN, block=True)
    if kind == ai_transport.RATE_LIMITED:
        return _end_paused(session, claim, result, now, reason="rate_limited", certainty=CERTAINTY_UNKNOWN, block=False)
    if kind == ai_transport.PROVIDER_ERROR:
        return _end_unknown(session, claim, result, now, reason=reason or "provider_error")
    if kind == ai_transport.UNKNOWN:
        return _end_unknown(session, claim, result, now, reason=reason or "timeout_after_dispatch")
    if kind == ai_transport.TLS_INVALID:
        return _end_failed(session, claim, result, now, reason="tls_invalid", certainty=CERTAINTY_NOT_SENT)
    if kind == ai_transport.POLICY:
        if sent:
            # A redirect / policy refusal after the request was written is
            # *not* proof the provider did not process it: keep the processing
            # certainty unknown so a retry requires an explicit risk ack, and
            # block the bad configuration.
            return _end_paused(session, claim, result, now, reason="endpoint_blocked", certainty=CERTAINTY_UNKNOWN, block=True)
        return _end_failed(session, claim, result, now, reason="endpoint_blocked", certainty=CERTAINTY_NOT_SENT)
    if kind == ai_transport.OUTPUT_INVALID:
        # A complete, successfully received but invalid model output *is* a
        # definite response. Strict candidate/contract failures are safely
        # retryable once with the same frozen input; the retry keeps the real
        # response_received certainty, never a fabricated not_sent claim.
        failure_reason = reason or "output_invalid"
        if (
            failure_reason in _CONFIRMED_RETRYABLE_REASONS
            and claim.attempt_no < MAX_ATTEMPTS
        ):
            delay = wait_seconds[min(claim.attempt_no - 1, len(wait_seconds) - 1)]
            return _retry_wait(
                session,
                claim,
                result,
                now,
                delay,
                certainty=CERTAINTY_RESPONSE,
                reason=failure_reason,
            )
        return _end_failed(
            session,
            claim,
            result,
            now,
            reason=failure_reason,
            certainty=CERTAINTY_RESPONSE,
        )
    if kind == ai_transport.NOT_SENT:
        return _end_failed(session, claim, result, now, reason=reason or "connection_unavailable", certainty=CERTAINTY_NOT_SENT)
    return _end_unknown(session, claim, result, now, reason=reason or "provider_error")


def _block_config_if_requested(session: Session, task: LocalAITask, claim: Claim, now: datetime) -> None:
    state = session.get(LocalAIState, task.profile_id)
    if state is not None:
        state.blocked_config_version = claim.config_version
        state.blocked_reason = "provider_rejected"
        state.updated_at = now


def _end_paused(session, claim, result, now, *, reason, certainty, block=False) -> bool:
    begin_immediate(session)
    try:
        attempt, execution, task = _context(session, claim)
        if execution.state not in ("dispatching", "claimed") or not _permit_ok(task, execution, claim, attempt):
            rollback(session)
            return False
        _finish_attempt(attempt, "paused", result, now)
        meta = _meta(certainty, permit_revoked_at=now)
        _close_execution(execution, "paused", meta, now)
        task.status = "paused"
        task.reason = reason
        task.runtime_meta_json = meta
        task.updated_at = now
        if block:
            _block_config_if_requested(session, task, claim, now)
        _cleanup_credentials(session, task.profile_id, now)
        session.commit()
        return True
    except Exception:
        rollback(session)
        raise


def _end_unknown(session, claim, result, now, *, reason) -> bool:
    begin_immediate(session)
    try:
        attempt, execution, task = _context(session, claim)
        if execution.state not in ("dispatching", "claimed") or not _permit_ok(task, execution, claim, attempt):
            rollback(session)
            return False
        _finish_attempt(attempt, "outcome_unknown", result, now)
        meta = _meta(CERTAINTY_UNKNOWN, permit_revoked_at=now)
        _close_execution(execution, "outcome_unknown", meta, now)
        task.status = "outcome_unknown"
        task.reason = reason
        task.runtime_meta_json = meta
        task.updated_at = now
        _cleanup_credentials(session, task.profile_id, now)
        session.commit()
        return True
    except Exception:
        rollback(session)
        raise


def _end_failed(session, claim, result, now, *, reason, certainty) -> bool:
    begin_immediate(session)
    try:
        attempt, execution, task = _context(session, claim)
        if not _permit_ok(task, execution, claim, attempt):
            rollback(session)
            return False
        if execution.state not in ("dispatching", "claimed"):
            rollback(session)
            return False
        _finish_attempt(attempt, "failed", result, now)
        meta = _meta(certainty, permit_revoked_at=now)
        _close_execution(execution, "failed", meta, now)
        task.status = "failed"
        task.reason = reason
        task.runtime_meta_json = meta
        task.updated_at = now
        _cleanup_credentials(session, task.profile_id, now)
        session.commit()
        return True
    except Exception:
        rollback(session)
        raise


def _retry_wait(
    session,
    claim,
    result,
    now,
    delay,
    *,
    certainty: str = CERTAINTY_NOT_SENT,
    reason: str | None = None,
) -> bool:
    begin_immediate(session)
    try:
        attempt, execution, task = _context(session, claim)
        if not _permit_ok(task, execution, claim, attempt) or execution.state not in ("dispatching", "claimed"):
            rollback(session)
            return False
        _finish_attempt(attempt, "retry_wait", result, now)
        next_at = now + timedelta(seconds=delay)
        meta = _meta(certainty, next_attempt_at=next_at)
        execution.state = "retry_wait"
        execution.runtime_meta_json = meta
        execution.ended_at = None
        task.status = "retry_wait"
        # Keep the definite failure reason for the yellow first-failure card;
        # the second failure replaces it with the final failed state.
        task.reason = reason
        task.runtime_meta_json = meta
        task.updated_at = now
        session.commit()
        return True
    except Exception:
        rollback(session)
        raise


def revoke_all_for_close(
    session: Session, *, now: datetime, release_profile: str = release_profiles.FULL
) -> dict[str, int]:
    """One transaction: revoke every unfinished permit for a stop-and-exit.

    Classification follows the persisted send evidence (spec §4.3): a task
    whose attempt was dispatched becomes ``outcome_unknown`` with the user-stop
    intent; an unsent task becomes ``paused``. A task already ``succeeded`` is
    never touched. Every referenced execution is ended and credentials are
    reconciled. Returns counts; the caller must not kill any worker when this
    raises or reports a failure.
    """
    begin_immediate(session)
    try:
        profile_id = _profile_id(session)
        rows = list(
            session.scalars(
                select(LocalAITask).where(LocalAITask.status.in_(LIVE_STATUSES))
            ).all()
        )
        rows = [
            task
            for task in rows
            if release_profiles.task_enabled(
                release_profile,
                source_kind=task.source_kind,
                task_type=task.task_type,
                listening_record_id=task.listening_record_id,
            )
        ]
        counts = {"paused": 0, "unknown": 0, "touched": 0}
        for task in rows:
            execution = None
            if task.current_execution_id:
                execution = session.get(LocalAIExecution, task.current_execution_id)
            dispatched = bool(execution is not None and execution.state == "dispatching")
            if dispatched:
                meta = _meta(CERTAINTY_UNKNOWN, user_stop=True, permit_revoked_at=now)
                task.status = "outcome_unknown"
                task.reason = "user_stop"
                if execution is not None:
                    _end_open_attempt(session, execution, now=now, dispatched=True)
                    _close_execution(execution, "outcome_unknown", meta, now)
                counts["unknown"] += 1
            else:
                meta = _meta(CERTAINTY_NOT_SENT, user_stop=True, permit_revoked_at=now)
                task.status = "paused"
                task.reason = "user_stop"
                if execution is not None and execution.ended_at is None:
                    _end_open_attempt(session, execution, now=now, dispatched=False)
                    _close_execution(execution, "paused", meta, now)
                counts["paused"] += 1
            task.runtime_meta_json = meta
            task.updated_at = now
            counts["touched"] += 1
        if rows:
            _cleanup_credentials(session, profile_id, now)
        session.commit()
        return counts
    except BaseException:
        rollback(session)
        raise


def recover_on_start(
    session: Session, *, now: datetime, release_profile: str = release_profiles.FULL
) -> dict[str, int]:
    """Cold-start classification only; never starts an outbound request."""
    begin_immediate(session)
    try:
        counts = {"paused": 0, "unknown": 0, "execution_ended": 0}
        profile_id = _profile_id(session)
        rows = list(session.scalars(select(LocalAITask).where(LocalAITask.status.in_(LIVE_STATUSES))).all())
        rows = [
            task
            for task in rows
            if release_profiles.task_enabled(
                release_profile,
                source_kind=task.source_kind,
                task_type=task.task_type,
                listening_record_id=task.listening_record_id,
            )
        ]
        for task in rows:
            execution = None
            if task.current_execution_id:
                execution = session.get(LocalAIExecution, task.current_execution_id)
            dispatched = bool(execution is not None and execution.state == "dispatching")
            if dispatched:
                task.status = "outcome_unknown"
                task.reason = "restart"
                task.runtime_meta_json = _meta(CERTAINTY_UNKNOWN, permit_revoked_at=now)
                counts["unknown"] += 1
            else:
                task.status = "paused"
                task.reason = "restart"
                task.runtime_meta_json = _meta(CERTAINTY_NOT_SENT, permit_revoked_at=now)
                counts["paused"] += 1
            task.updated_at = now
            if execution is not None and execution.ended_at is None:
                _end_open_attempt(session, execution, now=now, dispatched=dispatched)
                execution.state = task.status
                execution.runtime_meta_json = dict(task.runtime_meta_json)
                execution.ended_at = now
                counts["execution_ended"] += 1
        if rows:
            _cleanup_credentials(session, profile_id, now)
        session.commit()
        return counts
    except BaseException:
        rollback(session)
        raise


def active_task_snapshot(session: Session) -> dict[str, Any]:
    """Read-only counts used by the host's final close barrier.

    A database that has not been initialised yet has no profile and therefore
    zero tasks — a *legal* state, not an error. A real read failure still
    raises so the host can fail closed.
    """
    with read_scope(session):
        if session.scalars(select(LocalProfile)).first() is None:
            return {"live": 0, "pending_manual": 0, "counts": {}, "no_profile": True}
        rows = session.execute(
            select(LocalAITask.status, func.count()).group_by(LocalAITask.status)
        ).all()
        counts = {status: int(count) for status, count in rows}
        live = sum(counts.get(status, 0) for status in LIVE_STATUSES)
        return {"live": live, "pending_manual": counts.get("paused", 0), "counts": counts}


__all__ = [
    "CERTAINTY_NOT_SENT",
    "CERTAINTY_RESPONSE",
    "CERTAINTY_UNKNOWN",
    "Claim",
    "LIVE_STATUSES",
    "MAX_ATTEMPTS",
    "OP_CANCEL",
    "OP_CREATE",
    "OP_RESUME",
    "OP_RETRY",
    "active_task_snapshot",
    "cancel_task",
    "claim_next",
    "commit_dispatch_mark",
    "create_task",
    "finalize_failure",
    "finalize_success",
    "get_task",
    "list_tasks",
    "peek_operation",
    "recover_on_start",
    "require_task",
    "resume_task",
    "retry_task",
    "revoke_all_for_close",
    "task_out",
]
