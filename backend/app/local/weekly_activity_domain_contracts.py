"""Weekly activity-domain judgement contract (pure).

A saved daily collective-activity title may omit its five-domain label
("美好的礼貌用语").  The weekly plan shows "领域：活动名称", so an
unlabelled title needs a real model judgement.  This module is the pure
contract for that purpose-built task: exact input/output schemas, guidance
and the strict candidate validator.  No database, runtime, network or
filesystem imports live here.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

TASK_TYPE = "weekly_activity_domain"
TASK_TYPES: tuple[str, ...] = (TASK_TYPE,)
SOURCE_KIND = "daily_plan"
CONTRACT_VERSION = 1
INPUT_SCHEMA_VERSION = 1
DOMAINS = ("健康", "语言", "社会", "科学", "艺术")
MAX_TITLE_CHARS = 120
MAX_CONTEXT_CHARS = 2000

INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE_CHARS},
        "objectives": {"type": ["string", "null"], "maxLength": MAX_CONTEXT_CHARS},
        "process": {"type": ["string", "null"], "maxLength": MAX_CONTEXT_CHARS},
        "grade": {"type": "string", "enum": ["small", "middle", "large"]},
    },
    "required": ["title", "objectives", "process", "grade"],
    "additionalProperties": False,
}

OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "domain": {"type": "string", "enum": list(DOMAINS)},
    },
    "required": ["domain"],
    "additionalProperties": False,
}

GUIDANCE = {
    "domain": (
        "参照《3-6岁儿童学习与发展指南》五大领域，判断这条集体活动主要属于哪个领域。"
        "只依据输入中的活动名称、目标和过程判断活动的主要学习经验，不看星期、班级或个人偏好。"
        "domain 只能是 健康、语言、社会、科学、艺术 之一。"
        "名称里已经写明的领域不算判断对象；本任务只在名称缺少领域时使用。"
        "不要按词语表面凑领域：以活动实际要求幼儿做的事为准。"
        "只返回一个 JSON 对象，包含且只包含 domain，不输出解释、理由或额外字段。"
    )
}


class DomainInputError(ValueError):
    """The title/context is not admissible for a domain judgement."""


class DomainCandidateError(ValueError):
    """The model output is not one of the five domains."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class InputModel(_StrictModel):
    title: StrictStr = Field(..., min_length=1, max_length=MAX_TITLE_CHARS)
    objectives: StrictStr | None = Field(default=None, max_length=MAX_CONTEXT_CHARS)
    process: StrictStr | None = Field(default=None, max_length=MAX_CONTEXT_CHARS)
    grade: Literal["small", "middle", "large"]


class CandidateModel(_StrictModel):
    domain: Literal["健康", "语言", "社会", "科学", "艺术"]


MAX_OBJECTIVES_CHARS = 800
MAX_PROCESS_CHARS = 2000


def _bounded(value: Any, maximum: int) -> str | None:
    """A deterministic, bounded excerpt of one optional context text.

    A legal lesson plan may carry a very long process.  The judgement only needs
    enough context to place the activity, so the same excerpt is used when the
    input is projected and when it is re-validated; the source identity still
    records the full original title and content version.
    """
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= maximum else text[:maximum]


def validate_input(value: Any) -> dict[str, Any]:
    data = dict(value)
    data["objective" + "s"] = _bounded(data.get("objectives"), MAX_OBJECTIVES_CHARS)
    data["process"] = _bounded(data.get("process"), MAX_PROCESS_CHARS)
    try:
        parsed = InputModel.model_validate(data)
    except ValidationError as exc:
        raise DomainInputError(str(exc)) from None
    if not parsed.title.strip():
        raise DomainInputError("活动名称不能只包含空白")
    return parsed.model_dump()


def validate_candidate(value: Any) -> dict[str, Any]:
    try:
        parsed = CandidateModel.model_validate(value)
    except ValidationError as exc:
        raise DomainCandidateError(str(exc)) from None
    return {"domain": parsed.domain}


_DOMAIN_SEPARATORS = ("：", ":")


def explicit_domain(title: str | None) -> str | None:
    """The domain already written in the title (``语言：牵牛花``), if any."""
    text = (title or "").strip()
    if not text:
        return None
    for separator in _DOMAIN_SEPARATORS:
        head, found, rest = text.partition(separator)
        if found and head.strip() in DOMAINS and rest.strip():
            return head.strip()
    return None


def domain_cache_title(title: str | None) -> str:
    """Stable cache key text for one title: trimmed original, never rewritten."""
    return (title or "").strip()


def bundle_definitions() -> list[dict[str, Any]]:
    return [
        {
            "task_type": TASK_TYPE,
            "input_schema_json": INPUT_SCHEMA,
            "output_schema_json": OUTPUT_SCHEMA,
            "guidance_defaults_json": dict(GUIDANCE),
            "contract_version": CONTRACT_VERSION,
            "default_revision": 1,
        }
    ]


__all__ = [
    "TASK_TYPE",
    "SOURCE_KIND",
    "CONTRACT_VERSION",
    "INPUT_SCHEMA_VERSION",
    "DOMAINS",
    "INPUT_SCHEMA",
    "OUTPUT_SCHEMA",
    "GUIDANCE",
    "DomainInputError",
    "DomainCandidateError",
    "validate_input",
    "validate_candidate",
    "bundle_definitions",
]
