"""Persistent weekly-plan request receipts (business and export).

The helper never commits and never owns a transaction.  Callers pass a
trusted session/profile/action and a canonical fingerprint; the same
(profile_id, request_id) replays only when action and fingerprint match.

§11.6 freezes ``result_json`` to one flat versioned metadata object.  It
stores identifiers only: no content, snapshot/header/facts, path, DOCX,
context token or plaintext export id, and never duplicates the operation's
own id/request id.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ids import new_opaque_id
from app.local.errors import LocalWeeklyOperationConflict, LocalWeeklyInvalid
from app.local.models import (
    LocalWeeklyExportAttempt,
    LocalWeeklyExportToken,
    LocalWeeklyPlanOperation,
)
from app.local.weekly_plan_tokens import canonical_json

METADATA_KEYS = frozenset(
    {
        "schema_version",
        "weekly_plan_id",
        "draft_id",
        "draft_version",
        "confirmation_id",
        "confirmation_version",
        "snapshot_id",
        "token_id",
    }
)
OVERRIDE_SLOT_NAMES = (
    "collective_1",
    "collective_2",
    "free_choice_1",
    "focus_area",
)
_OVERRIDE_SLOT_NAME_SET = frozenset(OVERRIDE_SLOT_NAMES)
_OVERRIDE_PROOF_DOMAIN = b"kgm-weekly-plan-override-proof-v1\x00"
_SLOT_BODY_FIELDS = (
    "name",
    "shared_objectives",
    "guidance_points",
    "focus_guidance",
)
_FOCUS_BODY_FIELDS = (
    "context_kind",
    "area",
    "name",
    "objectives",
    "guidance",
    "support_strategy",
)


def fingerprint(action: str, payload: Any) -> str:
    raw = f"{action}\x00{canonical_json(payload)}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _override_keys(keys: Any) -> list[str]:
    if isinstance(keys, (str, bytes, Mapping)):
        raise LocalWeeklyInvalid("override keys 必须是槽位名数组")
    try:
        raw_keys = list(keys)
    except TypeError:
        raise LocalWeeklyInvalid("override keys 必须是槽位名数组") from None
    normalized: set[str] = set()
    for key in raw_keys:
        if not isinstance(key, str) or key not in _OVERRIDE_SLOT_NAME_SET:
            raise LocalWeeklyInvalid("override keys 含非法槽位名")
        normalized.add(key)
    if not normalized:
        raise LocalWeeklyInvalid("override keys 不能为空")
    return sorted(normalized)


def override_proof(
    *,
    profile_id: str,
    plan_id: str,
    request_id: str,
    input_fingerprint: str,
    draft_id: str,
    draft_version: int,
    previous_hash: str,
    draft_hash: str,
    keys: Any,
) -> str:
    """Domain-separated digest of the ids/hashes and sorted unique keys."""
    payload = {
        "profile_id": profile_id,
        "plan_id": plan_id,
        "request_id": request_id,
        "input_fingerprint": input_fingerprint,
        "draft_id": draft_id,
        "draft_version": draft_version,
        "previous_hash": previous_hash,
        "draft_hash": draft_hash,
        "keys": _override_keys(keys),
    }
    raw = _OVERRIDE_PROOF_DOMAIN + canonical_json(payload).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _daily_identity(item: Mapping[str, Any], *, section: str) -> tuple | None:
    if item.get("source_kind") != "daily_plan" or item.get("section") != section:
        return None
    daily_plan_id = item.get("daily_plan_id")
    content_id = item.get("content_id")
    content_version = item.get("content_version")
    content_hash = item.get("content_hash")
    group_id = item.get("group_id")
    game_id = item.get("game_id")
    if not all(
        isinstance(value, str) and value
        for value in (
            daily_plan_id,
            content_id,
            content_hash,
            group_id,
            game_id,
        )
    ):
        return None
    if type(content_version) is not int or content_version < 1:
        return None
    return (
        daily_plan_id,
        content_id,
        content_version,
        content_hash,
        section,
        group_id,
        game_id,
    )


def _content_slot(content: Mapping[str, Any], key: str) -> Any:
    if key == "focus_area":
        return content.get("focus_area")
    slots = content.get("outdoor_game_slots")
    if slots is None:
        return None
    if not isinstance(slots, Mapping):
        raise LocalWeeklyInvalid("周计划户外槽位不合法")
    return slots.get(key)


def changed_daily_overrides(previous: Any, current: Any) -> list[str]:
    """Sorted slots with same daily identity/section/group/game and changed body."""
    if not isinstance(previous, Mapping) or not isinstance(current, Mapping):
        raise LocalWeeklyInvalid("周计划内容必须是对象")
    changed: list[str] = []
    for key in sorted(OVERRIDE_SLOT_NAMES):
        old = _content_slot(previous, key)
        new = _content_slot(current, key)
        if old is None or new is None:
            continue
        if not isinstance(old, Mapping) or not isinstance(new, Mapping):
            raise LocalWeeklyInvalid("周计划槽位必须是对象")
        section = "post_group_games" if key == "focus_area" else "morning_games"
        old_identity = _daily_identity(old, section=section)
        new_identity = _daily_identity(new, section=section)
        if old_identity is None or old_identity != new_identity:
            continue
        fields = _FOCUS_BODY_FIELDS if key == "focus_area" else _SLOT_BODY_FIELDS
        if any(old.get(field) != new.get(field) for field in fields):
            changed.append(key)
    return changed


def _override_proof_value(value: Any) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise LocalWeeklyInvalid("回执 override_proof 必须是 64 位小写十六进制")
    return value


def _optional_id(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not (1 <= len(value) <= 32):
        raise LocalWeeklyInvalid(f"回执 {label} 不合法")
    return value


def _optional_version(value: Any, label: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise LocalWeeklyInvalid(f"回执 {label} 不合法")
    return value


def validate_metadata(
    result: Any,
    *,
    weekly_plan_id: str | None,
    draft_id: str | None,
    draft_version: int | None,
    confirmation_id: str | None,
    confirmation_version: int | None,
    snapshot_id: str | None,
    token_id: str | None,
    action: str | None = None,
) -> dict:
    if not isinstance(result, dict):
        raise LocalWeeklyInvalid("回执 metadata 字段不完整")
    schema_version = result.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version not in (1, 2)
    ):
        raise LocalWeeklyInvalid("回执 metadata schema_version 必须为 1 或 2")
    if schema_version == 2:
        if action != "save":
            raise LocalWeeklyInvalid("回执 metadata V2 仅允许保存操作")
        expected_keys = METADATA_KEYS | {"override_proof"}
    else:
        expected_keys = METADATA_KEYS
    if set(result) != expected_keys:
        raise LocalWeeklyInvalid("回执 metadata 字段不完整")
    values = {
        "weekly_plan_id": _optional_id(result.get("weekly_plan_id"), "weekly_plan_id"),
        "draft_id": _optional_id(result.get("draft_id"), "draft_id"),
        "draft_version": _optional_version(
            result.get("draft_version"), "draft_version"
        ),
        "confirmation_id": _optional_id(
            result.get("confirmation_id"), "confirmation_id"
        ),
        "confirmation_version": _optional_version(
            result.get("confirmation_version"), "confirmation_version"
        ),
        "snapshot_id": _optional_id(result.get("snapshot_id"), "snapshot_id"),
        "token_id": _optional_id(result.get("token_id"), "token_id"),
    }
    pairs = (
        ("draft_id", "draft_version"),
        ("confirmation_id", "confirmation_version"),
        ("snapshot_id", "token_id"),
    )
    for left, right in pairs:
        if (values[left] is None) != (values[right] is None):
            raise LocalWeeklyInvalid("回执引用必须成对完整")
    if values["confirmation_id"] is not None and values["draft_id"] is None:
        raise LocalWeeklyInvalid("确认回执必须带原草稿引用")
    expected = {
        "weekly_plan_id": weekly_plan_id,
        "draft_id": draft_id,
        "draft_version": draft_version,
        "confirmation_id": confirmation_id,
        "confirmation_version": confirmation_version,
        "snapshot_id": snapshot_id,
        "token_id": token_id,
    }
    if values != expected:
        raise LocalWeeklyInvalid("回执 metadata 与结果列不一致")
    if schema_version == 2:
        values["override_proof"] = _override_proof_value(
            result.get("override_proof")
        )
    return values


def find_receipt(
    session: Session,
    *,
    profile_id: str,
    request_id: str,
    action: str | None = None,
    fingerprint: str | None = None,
) -> LocalWeeklyPlanOperation | None:
    row = session.scalars(
        select(LocalWeeklyPlanOperation).where(
            LocalWeeklyPlanOperation.profile_id == profile_id,
            LocalWeeklyPlanOperation.request_id == request_id,
        )
    ).first()
    if row is None:
        return None
    if action is not None and row.action != action:
        raise LocalWeeklyOperationConflict()
    if fingerprint is not None and row.input_fingerprint != fingerprint:
        raise LocalWeeklyOperationConflict()
    return row


def store_receipt(
    session: Session,
    *,
    profile_id: str,
    request_id: str,
    action: str,
    fingerprint: str,
    result: dict,
    **result_fields: Any,
) -> LocalWeeklyPlanOperation:
    validate_metadata(
        result,
        weekly_plan_id=result_fields.get("weekly_plan_id"),
        draft_id=result_fields.get("result_draft_id"),
        draft_version=result_fields.get("result_draft_version"),
        confirmation_id=result_fields.get("result_confirmed_id"),
        confirmation_version=result_fields.get("result_confirmed_version"),
        snapshot_id=result_fields.get("result_snapshot_id"),
        token_id=result_fields.get("result_token_id"),
        action=action,
    )
    row = LocalWeeklyPlanOperation(
        id=new_opaque_id(),
        profile_id=profile_id,
        request_id=request_id,
        action=action,
        input_fingerprint=fingerprint,
        result_json=result,
        **result_fields,
    )
    session.add(row)
    session.flush()
    return row


def invalidate_in_progress(session: Session, *, now=None) -> int:
    """Mark interrupted native attempts indeterminate; never delete history."""
    from app.local.base import utc_now

    stamp = now or utc_now()
    rows = session.scalars(
        select(LocalWeeklyExportAttempt).where(
            LocalWeeklyExportAttempt.status == "in_progress"
        )
    ).all()
    for row in rows:
        row.status = "indeterminate"
        row.byte_size = 0
        row.result_hash = None
        row.ended_at = stamp
        token = session.get(LocalWeeklyExportToken, row.token_id)
        if token is not None and token.consumed_at is None:
            token.consumed_at = stamp
    session.flush()
    return len(rows)


def replay(row: LocalWeeklyPlanOperation) -> dict:
    return dict(row.result_json)
