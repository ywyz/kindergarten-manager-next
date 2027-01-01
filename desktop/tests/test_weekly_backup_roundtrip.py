"""End-to-end weekly history backup/restore regression (local + loopback TLS WebDAV).

Uses real local services, the existing synthetic weekly fixture, real
SnapshotService / RestoreCore roundtrips, and the real TLS WebDAV transport
against the existing loopback test server. A tampered isolated copy must be
rejected by real snapshot validation without publishing or advancing a chain.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import date, datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

import backup_chain
import maintenance_host as mh
import test_webdav_backup as webdav_support
from app.local import (
    ai_task_service,
    backup_validate,
    weekly_ai_candidates,
    weekly_ai_inputs,
    weekly_ai_service,
    weekly_plan_content,
    weekly_plan_service,
)
from app.local.backup_snapshot import SnapshotService
from app.local.models import (
    LocalAIAttempt,
    LocalAICandidate,
    LocalAIExecution,
    LocalAIInput,
    LocalAIOperation,
    LocalAITask,
    LocalWeeklyPlanAIAdoption,
    LocalWeeklyPlanConfirmation,
    LocalWeeklyPlanContent,
)
from app.local.restore_service import RestoreCore
from app.local.restore_types import MaintenanceHooks
from app.local.runtime import LocalRuntime
from app.local.weekly_plan_tokens import scope_hash
from tests.local.backup_fixture_support import (
    database_fingerprint,
    resource_fingerprint,
)
from tests.local.support import assert_inside
from webdav_credentials import WebdavEndpoint

DAY = date(2026, 9, 8)
FREE_NAME = "自选骑行闯关"
COLLECTIVE_NAME = "老狼老狼几点了"
SCOPE = scope_hash("scope")
APP_VERSION = "weekly-backup-roundtrip-test"
SOURCE_IDENTITY = {"fixture": "weekly-backup-roundtrip"}
THEME_AI = "秋天主题活动"
THEME_OVERRIDE = "教师调整主题"
FREE_OBJECTIVE_INPUT = "能选择自己的骑行路线；能控制速度绕过障碍；能和同伴轮流骑行"
FREE_OBJECTIVE_POINTS = [
    "能选择自己的骑行路线",
    "能控制速度绕过障碍",
    "能和同伴轮流骑行",
]
OVERRIDE_SLOT_KEY = "collective_1"
OVERRIDE_VALUES = {
    "name": "老狼老狼几点了（教师改编）",
    "shared_objectives": "听信号并注意躲闪",
    "guidance_points": "教师改编指导",
    "focus_guidance": "教师改编重点",
}
SOURCE_IDENTITY_KEYS = (
    "source_kind", "manual_item_id", "daily_plan_id", "content_id",
    "content_version", "content_hash", "section", "group_id", "game_id",
)
_ZERO_WEEKLY_AI = {
    "inputs": 0, "tasks": 0, "executions": 0, "candidates": 0,
    "attempts": 0, "adoptions": 0, "operations": 0,
}


class _Hooks(MaintenanceHooks):
    def wait_host_idle(self, cancel: threading.Event) -> bool:
        return not cancel.is_set()

    def stop_transport(self) -> bool:
        return True


class _SyntheticEndpointStore:
    """Synthetic configured endpoint; transport and MAC are real."""

    def __init__(self, endpoint: WebdavEndpoint):
        self._endpoint = endpoint

    def load(self) -> WebdavEndpoint:
        return self._endpoint

    def status(self) -> dict:
        return {
            "configured": True,
            "url": self._endpoint.url,
            "username": self._endpoint.username,
            "password_available": True,
        }


@contextmanager
def _weekly_case():
    # Import inside the helper: never expose the unittest TestCase at module
    # scope or collect a duplicate test class. ``doCleanups`` owns temp cleanup.
    from tests.local.test_weekly_free_choice_backup_regression import (
        WeeklyFreeChoiceBackupRegressionTests,
    )

    case = WeeklyFreeChoiceBackupRegressionTests()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def _temp_path(case, name: str) -> Path:
    """Validate a new temporary path before any mkdir/copy/write happens."""
    path = case.tmp_root / name
    assert path.parent == case.tmp_root
    assert_inside(case.tmp_root, path)
    return path


def _json_default(value: object) -> object:
    if isinstance(value, (bytes, bytearray)):
        return {"$bytes": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"not canonical JSON: {type(value)!r}")


def _canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False, default=_json_default,
    )


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_canonical(value: object) -> str:
    return _sha_text(_canonical(value))


def _row_evidence(db_path: Path) -> dict[str, dict[str, object]]:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        tables = sorted(
            str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        )
        result: dict[str, dict[str, object]] = {}
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            encoded = sorted(
                _canonical(dict(row))
                for row in connection.execute(f"SELECT * FROM {quoted}").fetchall()
            )
            result[table] = {
                "count": len(encoded),
                "sha256": _sha_text(_canonical(encoded)),
            }
        return result
    finally:
        connection.close()


def _assert_records_equal(source_db: Path, restored_db: Path, label: str) -> None:
    expected = _row_evidence(source_db)
    actual = _row_evidence(restored_db)
    assert set(actual) == set(expected), f"{label}: table set differs"
    for table in sorted(expected):
        assert actual[table] == expected[table], f"{label}: {table} differs"


def _copy_sqlite(source: Path, target: Path) -> None:
    src = sqlite3.connect(str(source))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _input_evidence(inp: LocalAIInput) -> dict[str, object]:
    assert isinstance(inp.dependencies_json, dict)
    assert isinstance(inp.payload_json, dict)
    manifest = inp.dependencies_json["_server_manifest"]
    assert isinstance(manifest, dict)
    payload = inp.payload_json
    return {
        "id": inp.id,
        "task_type": inp.task_type,
        "source_kind": inp.source_kind,
        "source_revision": inp.source_revision,
        "weekly_draft_id": inp.weekly_draft_id,
        "create_operation_id": inp.create_operation_id,
        "input_schema_version": inp.input_schema_version,
        "manifest_schema_version": manifest["schema_version"],
        "payload_schema_version": payload["schema_version"],
        "dependency_hash": inp.dependency_hash,
        "payload_sha256": _sha_canonical(payload),
        "dependencies_sha256": _sha_canonical(inp.dependencies_json),
        "target_hashes_sha256": _sha_canonical(inp.target_hashes_json),
    }


def _text_or_empty(value: object) -> str:
    return "" if value is None else str(value)


def _assert_game_v1_input(inp: LocalAIInput) -> None:
    assert inp.input_schema_version == 1
    assert inp.dependencies_json["_server_manifest"]["schema_version"] == 1
    assert inp.payload_json["schema_version"] == 1


def _assert_side_input_contract(
    inp: LocalAIInput,
    *,
    input_version: str,
    before_slot: dict,
    after_slot: dict,
) -> None:
    assert input_version in ("v1", "v2")
    assert inp.task_type in (
        "weekly_environment_setup", "weekly_materials_generate",
    )
    schema = 2 if input_version == "v2" else 1
    assert inp.input_schema_version == schema
    manifest = inp.dependencies_json["_server_manifest"]
    assert manifest["schema_version"] == schema
    assert manifest["task_type"] == inp.task_type
    payload = inp.payload_json
    assert payload["schema_version"] == 1
    assert payload["task_type"] == inp.task_type
    selected = payload["selection"]["outdoor_game_slots"]["free_choice_1"]
    assert isinstance(selected, dict)
    is_v2 = input_version == "v2"
    assert selected["origin"] == ("weekly_saved" if is_v2 else "daily_plan")
    handle = selected.get("source_handle")
    prefix = "w" if is_v2 else "m"
    assert isinstance(handle, str)
    assert re.fullmatch(rf"{prefix}[0-9]{{1,5}}", handle)
    assert handle in manifest["handles"]
    entry = manifest["handles"][handle]
    assert entry["kind"] == ("weekly_morning_game" if is_v2 else "morning_game")
    assert entry["date"] == DAY.isoformat()
    assert entry["group_kind"] == "free_choice"
    assert before_slot["source_kind"] == after_slot["source_kind"] == "daily_plan"
    selected_value = (
        inp.dependencies_json["selected"]["outdoor_game_slots"]["free_choice_1"]["value"]
    )
    assert selected_value["source_kind"] == "daily_plan"
    for key in (
        "daily_plan_id",
        "content_id",
        "content_version",
        "content_hash",
        "group_id",
        "game_id",
    ):
        assert (
            before_slot[key] == after_slot[key] == entry[key] == selected_value[key]
        )
    assert (
        entry["name"]
        == selected["name"]
        == selected_value["name"]
        == before_slot["name"]
        == after_slot["name"]
        == FREE_NAME
    )
    before_objective = _text_or_empty(before_slot["shared_objectives"])
    after_objective = after_slot["shared_objectives"]
    assert isinstance(after_objective, str)
    assert (
        weekly_plan_content.parse_free_choice_objective_points(after_objective)
        == FREE_OBJECTIVE_POINTS
    )
    assert after_objective != before_objective
    if is_v2:
        assert selected["shared_objectives"] == after_objective
        assert entry["shared_objectives"] == after_objective
        assert selected_value["shared_objectives"] == after_objective
        assert selected["shared_objectives"] != before_objective
    else:
        assert _text_or_empty(selected["shared_objectives"]) == before_objective
        assert _text_or_empty(entry["shared_objectives"]) == before_objective
        assert _text_or_empty(selected_value["shared_objectives"]) == before_objective
        assert _text_or_empty(selected["shared_objectives"]) != after_objective
    for field in ("guidance_points", "focus_guidance"):
        assert _text_or_empty(before_slot[field]) == _text_or_empty(after_slot[field])
        assert _text_or_empty(selected[field]) == _text_or_empty(after_slot[field])
        assert _text_or_empty(entry[field]) == _text_or_empty(after_slot[field])
        assert (
            _text_or_empty(selected_value[field])
            == _text_or_empty(after_slot[field])
        )


def _count(session, model, *conditions) -> int:
    statement = select(func.count()).select_from(model)
    for condition in conditions:
        statement = statement.where(condition)
    return int(session.scalar(statement) or 0)


def _weekly_ai_state(session) -> dict[str, int]:
    weekly_kinds = (
        weekly_ai_service.GAMES, weekly_ai_service.COLUMNS,
        weekly_ai_service.MATERIALS, weekly_ai_service.ADOPT,
    )
    attempts = int(
        session.scalar(
            select(func.count()).select_from(LocalAIAttempt)
            .join(LocalAIExecution, LocalAIAttempt.execution_id == LocalAIExecution.id)
            .where(LocalAIExecution.source_kind == "weekly_plan")
        ) or 0
    )
    return {
        "inputs": _count(session, LocalAIInput, LocalAIInput.source_kind == "weekly_plan"),
        "tasks": _count(session, LocalAITask, LocalAITask.source_kind == "weekly_plan"),
        "executions": _count(
            session, LocalAIExecution, LocalAIExecution.source_kind == "weekly_plan"
        ),
        "candidates": _count(
            session, LocalAICandidate, LocalAICandidate.source_kind == "weekly_plan"
        ),
        "attempts": attempts,
        "adoptions": _count(session, LocalWeeklyPlanAIAdoption),
        "operations": _count(
            session, LocalAIOperation, LocalAIOperation.operation_kind.in_(weekly_kinds)
        ),
    }


def _assert_no_weekly_ai(session) -> None:
    assert _weekly_ai_state(session) == _ZERO_WEEKLY_AI


def _selector(session, *, profile_id: str, plan_id: str, category: str) -> dict:
    detail = weekly_plan_service.get_detail(
        session, profile_id=profile_id, plan_id=plan_id
    )
    source = next(
        item for item in detail["source_candidates"]
        if item["category"] == category and item["date"] == DAY.isoformat()
    )
    return {
        key: source[key] for key in (
            "source_kind", "daily_plan_id", "content_id", "content_version",
            "content_hash", "section", "group_id", "game_id",
        )
    }


def _history(session, plan_id: str) -> list[dict]:
    return [
        {"id": row.id, "version": row.version, "content_hash": row.content_hash}
        for row in session.scalars(
            select(LocalWeeklyPlanContent)
            .where(LocalWeeklyPlanContent.weekly_plan_id == plan_id)
            .order_by(LocalWeeklyPlanContent.version)
        ).all()
    ]


def _assert_inputs_preserved(session, inputs: dict[str, dict]) -> None:
    for input_id, expected in inputs.items():
        current = session.get(LocalAIInput, input_id, populate_existing=True)
        assert current is not None, f"missing AI input {input_id}"
        assert _input_evidence(current) == expected, f"AI input {input_id} differs"


def _assert_task_never_executed(session, task_id: str) -> None:
    assert session.scalars(
        select(LocalAIExecution).where(LocalAIExecution.task_id == task_id)
    ).all() == []
    assert session.scalars(
        select(LocalAICandidate).where(LocalAICandidate.task_id == task_id)
    ).all() == []


def _create_weekly_task(
    session, runtime: LocalRuntime, *, profile_id: str, plan_id: str,
    version: int, operation_kind: str, task_type: str, target: str,
    input_version: str,
) -> str:
    if input_version not in ("v1", "v2"):
        raise AssertionError(f"unsupported input_version: {input_version}")
    if input_version == "v1" and task_type in (
        "weekly_environment_setup", "weekly_materials_generate",
    ):
        actual_projection = weekly_ai_inputs.project_weekly_input
        projection_scope = patch.object(
            weekly_ai_inputs,
            "project_weekly_input",
            partial(actual_projection, input_schema_version=1),
        )
    else:
        projection_scope = nullcontext()
    with projection_scope:
        result, created = weekly_ai_service.create_weekly_tasks(
            session,
            runtime=runtime,
            profile_id=profile_id,
            plan_id=plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=version,
            operation_kind=operation_kind,
            task_specs=[weekly_ai_service.WeeklyTaskSpec(task_type, target)],
        )
    assert created
    return result["tasks"][0]["task_id"]


def _create_unrun_side_tasks(
    session, runtime: LocalRuntime, *, profile_id: str, plan_id: str,
    version: int, input_version: str, before_slot: dict, after_slot: dict,
) -> dict:
    env_task_id = _create_weekly_task(
        session, runtime, profile_id=profile_id, plan_id=plan_id, version=version,
        operation_kind=weekly_ai_service.COLUMNS,
        task_type="weekly_environment_setup", target="environment_setup",
        input_version=input_version,
    )
    mat_task_id = _create_weekly_task(
        session, runtime, profile_id=profile_id, plan_id=plan_id, version=version,
        operation_kind=weekly_ai_service.MATERIALS,
        task_type="weekly_materials_generate", target="materials",
        input_version=input_version,
    )
    env_task = session.get(LocalAITask, env_task_id, populate_existing=True)
    mat_task = session.get(LocalAITask, mat_task_id, populate_existing=True)
    env_input = session.get(LocalAIInput, env_task.input_id, populate_existing=True)
    mat_input = session.get(LocalAIInput, mat_task.input_id, populate_existing=True)
    assert env_task.status == "pending" and mat_task.status == "pending"
    assert env_input.task_type == "weekly_environment_setup"
    assert mat_input.task_type == "weekly_materials_generate"
    assert env_input.source_revision == version and mat_input.source_revision == version
    _assert_side_input_contract(
        env_input, input_version=input_version,
        before_slot=before_slot, after_slot=after_slot,
    )
    _assert_side_input_contract(
        mat_input, input_version=input_version,
        before_slot=before_slot, after_slot=after_slot,
    )
    env_input_id = env_input.id
    mat_input_id = mat_input.id
    env_evidence = _input_evidence(env_input)
    mat_evidence = _input_evidence(mat_input)
    cancelled, abort_id, abort_kind = ai_task_service.cancel_task(
        session, task_id=env_task_id, expected_execution_id=None,
        request_id=str(uuid.uuid4()), source_kind="weekly_plan",
        weekly_plan_id=plan_id,
    )
    assert cancelled["status"] == "cancelled"
    assert abort_id is None and abort_kind == "none"
    recovery = ai_task_service.recover_on_start(session, now=ai_task_service._now())
    assert recovery["unknown"] == 0 and recovery["paused"] >= 1
    session.expire_all()
    env_task = session.get(LocalAITask, env_task_id)
    mat_task = session.get(LocalAITask, mat_task_id)
    assert env_task.status == "cancelled"
    assert mat_task.status == "paused" and mat_task.reason == "restart"
    assert env_task.current_execution_id is None
    assert mat_task.current_execution_id is None
    _assert_task_never_executed(session, env_task_id)
    _assert_task_never_executed(session, mat_task_id)
    return {
        "env_task_id": env_task_id,
        "mat_task_id": mat_task_id,
        "env_input_id": env_input_id,
        "mat_input_id": mat_input_id,
        "inputs": {env_input_id: env_evidence, mat_input_id: mat_evidence},
        "by_task": {env_task_id: env_evidence, mat_task_id: mat_evidence},
    }


def _save_theme_preserving_inputs(
    session, *, profile_id: str, plan_id: str, version: int, side: dict, theme: str
) -> int:
    saved = weekly_plan_service.save_draft(
        session, profile_id=profile_id, request_id=str(uuid.uuid4()),
        plan_id=plan_id, expected_draft_version=version, patch={"theme": theme},
    )
    session.expire_all()
    _assert_inputs_preserved(session, side["inputs"])
    assert session.get(LocalAITask, side["env_task_id"]).status == "cancelled"
    assert session.get(LocalAITask, side["mat_task_id"]).status == "paused"
    return saved["draft"]["version"]


def _assert_scoped_content(content: dict, candidate_id: str) -> None:
    assert content["theme"] == THEME_AI
    slot = content["outdoor_game_slots"]["free_choice_1"]
    assert slot["source_kind"] == "daily_plan"
    assert slot["name"] == FREE_NAME
    assert slot["guidance_points"] == "教师指导"
    assert slot["focus_guidance"] == "教师重点"
    assert (
        weekly_plan_content.parse_free_choice_objective_points(slot["shared_objectives"])
        == FREE_OBJECTIVE_POINTS
    )
    assert (
        content["ai_provenance"]["game_scopes"]["free_choice_1"]["candidate_id"]
        == candidate_id
    )


def _assert_teacher_override_slot(slot: dict, source_identity: dict, values: dict) -> None:
    assert slot["source_kind"] == "daily_plan"
    for key, value in source_identity.items():
        assert slot[key] == value, key
    for key, value in values.items():
        assert slot[key] == value, key


def _confirm_and_capture(
    session, runtime: LocalRuntime, *, profile_id: str, plan_id: str,
    version: int, kind: str,
) -> dict:
    preview = weekly_plan_service.confirmation_preview(
        session, runtime=runtime, profile_id=profile_id,
        launch_id=runtime.launch_id, session_scope_hash=SCOPE,
        plan_id=plan_id, expected_draft_version=version,
    )
    confirmed = weekly_plan_service.confirm(
        session, runtime=runtime, profile_id=profile_id,
        launch_id=runtime.launch_id, session_scope_hash=SCOPE,
        request_id=str(uuid.uuid4()), plan_id=plan_id,
        expected_draft_version=version, context_token=preview["preview_token"],
        ack_missing=True, ack_stale=True, note=None,
    )
    session.expire_all()
    detail = weekly_plan_service.get_detail(session, profile_id=profile_id, plan_id=plan_id)
    confirmation_id = confirmed["confirmation"]["id"]
    confirmation = session.get(
        LocalWeeklyPlanConfirmation, confirmation_id, populate_existing=True
    )
    assert confirmation is not None
    assert detail["confirmed"]["id"] == confirmation_id
    return {
        "kind": kind,
        "label": kind,
        "profile_id": profile_id,
        "plan_id": plan_id,
        "expected_content": detail["draft"]["content"],
        "final_draft_id": detail["draft"]["id"],
        "final_version": detail["draft"]["version"],
        "final_content_hash": detail["draft"]["content_hash"],
        "expected_theme": detail["draft"]["content"]["theme"],
        "history": _history(session, plan_id),
        "confirmation": {
            "id": confirmation.id,
            "version": confirmation.version,
            "draft_version": confirmation.draft_version,
            "snapshot_hash": confirmation.snapshot_hash,
            "facts_hash": confirmation.facts_hash,
        },
        "active_snapshot": ai_task_service.active_task_snapshot(session),
        "ai_state": _weekly_ai_state(session),
    }


def _prepare_scoped_ai(case, session, input_version: str) -> dict:
    profile_id = case.profile.id
    plan_id = case.plan_id
    case._select_daily_free_choice()
    session.expire_all()
    before_detail = weekly_plan_service.get_detail(
        session, profile_id=profile_id, plan_id=plan_id
    )
    before_slot = copy.deepcopy(
        before_detail["draft"]["content"]["outdoor_game_slots"]["free_choice_1"]
    )
    assert before_slot["source_kind"] == "daily_plan"
    assert before_slot["name"] == FREE_NAME
    adopted = case._adopt_scoped_free_choice(FREE_OBJECTIVE_INPUT)
    version = adopted["draft"]["version"]
    session.expire_all()
    after_detail = weekly_plan_service.get_detail(
        session, profile_id=profile_id, plan_id=plan_id
    )
    after_slot = copy.deepcopy(
        after_detail["draft"]["content"]["outdoor_game_slots"]["free_choice_1"]
    )
    assert after_slot["source_kind"] == "daily_plan"
    assert after_slot["name"] == FREE_NAME
    candidate = session.scalars(
        select(LocalAICandidate).where(
            LocalAICandidate.weekly_plan_id == plan_id,
            LocalAICandidate.source_kind == "weekly_plan",
        )
    ).one()
    candidate_id = candidate.id
    candidate_hash = candidate.candidate_hash
    assert candidate.schema_version == 1
    candidate_contract_version = candidate.contract_version
    game_task_id = candidate.task_id
    execution_id = candidate.execution_id
    adoption_row = session.scalars(
        select(LocalWeeklyPlanAIAdoption).where(
            LocalWeeklyPlanAIAdoption.weekly_plan_id == plan_id
        )
    ).one()
    assert adoption_row.candidate_id == candidate_id
    assert adoption_row.draft_id == adopted["draft"]["id"]
    assert adoption_row.draft_version == adopted["draft"]["version"]
    assert adoption_row.target_key == "games"
    assert adoption_row.operation_id == adopted["operation_id"]
    adoption_id = adoption_row.id
    adoption_before_hash = adoption_row.before_hash
    adoption_after_hash = adoption_row.after_hash
    adoption_operation_id = adoption_row.operation_id
    side = _create_unrun_side_tasks(
        session, case.runtime, profile_id=profile_id, plan_id=plan_id,
        version=version, input_version=input_version,
        before_slot=before_slot, after_slot=after_slot,
    )
    version = _save_theme_preserving_inputs(
        session, profile_id=profile_id, plan_id=plan_id, version=version,
        side=side, theme=THEME_AI,
    )
    detail = weekly_plan_service.get_detail(session, profile_id=profile_id, plan_id=plan_id)
    assert detail["draft"]["content"]["outdoor_game_slots"]["free_choice_1"] == after_slot
    _assert_scoped_content(detail["draft"]["content"], candidate_id)
    info = _confirm_and_capture(
        session, case.runtime, profile_id=profile_id, plan_id=plan_id,
        version=version, kind="scoped_ai",
    )
    game_task = session.get(LocalAITask, game_task_id, populate_existing=True)
    game_input = session.get(LocalAIInput, game_task.input_id, populate_existing=True)
    assert game_input is not None and game_input.task_type == "weekly_games_select"
    _assert_game_v1_input(game_input)
    game_input_id = game_input.id
    game_evidence = _input_evidence(game_input)
    execution = session.get(LocalAIExecution, execution_id, populate_existing=True)
    candidate_detail = weekly_ai_candidates.get_candidate(
        session, profile_id=profile_id, plan_id=plan_id, candidate_id=candidate_id
    )
    info["inputs"] = {game_input_id: game_evidence, **side["inputs"]}
    info["tasks"] = {
        game_task_id: {"status": "succeeded", "input": game_evidence},
        side["env_task_id"]: {
            "status": "cancelled", "input": side["by_task"][side["env_task_id"]],
        },
        side["mat_task_id"]: {
            "status": "paused", "input": side["by_task"][side["mat_task_id"]],
        },
    }
    info.update({
        "label": f"scoped_ai-{input_version}",
        "input_version": input_version,
        "before_slot": before_slot,
        "after_slot": after_slot,
        "game_task_id": game_task_id,
        "game_input_id": game_input_id,
        "env_task_id": side["env_task_id"],
        "env_input_id": side["env_input_id"],
        "mat_task_id": side["mat_task_id"],
        "mat_input_id": side["mat_input_id"],
        "candidate_id": candidate_id,
        "candidate_hash": candidate_hash,
        "candidate_contract_version": candidate_contract_version,
        "execution_id": execution_id,
        "execution_state": execution.state,
        "candidate_data": candidate_detail["data"],
        "adoption_id": adoption_id,
        "adoption_request_id": adopted["request_id"],
        "adoption_draft_id": adopted["draft"]["id"],
        "adoption_draft_version": adopted["draft"]["version"],
        "adoption_draft_hash": adopted["draft"]["content_hash"],
        "adoption_before_hash": adoption_before_hash,
        "adoption_after_hash": adoption_after_hash,
        "adoption_operation_id": adoption_operation_id,
        "slot_key": "free_choice_1",
    })
    return info


def _prepare_teacher_override(case, session) -> dict:
    profile_id = case.profile.id
    plan_id = case.plan_id
    version = case.version
    selector = _selector(
        session, profile_id=profile_id, plan_id=plan_id, category="collective"
    )
    saved = weekly_plan_service.save_draft(
        session, profile_id=profile_id, request_id=str(uuid.uuid4()),
        plan_id=plan_id, expected_draft_version=version,
        patch={"outdoor_game_slots": {"collective_1": selector}},
    )
    version = saved["draft"]["version"]
    detail = weekly_plan_service.get_detail(session, profile_id=profile_id, plan_id=plan_id)
    original_slot = detail["draft"]["content"]["outdoor_game_slots"][OVERRIDE_SLOT_KEY]
    assert original_slot["source_kind"] == "daily_plan"
    assert original_slot["name"] == COLLECTIVE_NAME
    source_identity = {key: original_slot[key] for key in SOURCE_IDENTITY_KEYS}
    saved = weekly_plan_service.save_draft(
        session, profile_id=profile_id, request_id=str(uuid.uuid4()),
        plan_id=plan_id, expected_draft_version=version,
        patch={
            "theme": THEME_OVERRIDE,
            "outdoor_game_slots": {
                OVERRIDE_SLOT_KEY: {
                    "source_kind": "teacher_override", **OVERRIDE_VALUES,
                }
            },
        },
    )
    version = saved["draft"]["version"]
    session.expire_all()
    detail = weekly_plan_service.get_detail(session, profile_id=profile_id, plan_id=plan_id)
    slot = detail["draft"]["content"]["outdoor_game_slots"][OVERRIDE_SLOT_KEY]
    _assert_teacher_override_slot(slot, source_identity, OVERRIDE_VALUES)
    _assert_no_weekly_ai(session)
    info = _confirm_and_capture(
        session, case.runtime, profile_id=profile_id, plan_id=plan_id,
        version=version, kind="teacher_override",
    )
    info.update({
        "inputs": {},
        "tasks": {},
        "slot_key": OVERRIDE_SLOT_KEY,
        "source_identity": source_identity,
        "override_values": dict(OVERRIDE_VALUES),
    })
    return info


def _prepare_scenario(case, kind: str, input_version: str | None) -> dict:
    # Historical V1 and current V2 scoped-AI histories each build their own
    # fresh synthetic archive; V1 forces the old projection only for its two
    # side-task creations, while V2 uses the true default projection. The
    # teacher-override scenario has no weekly AI input generation.
    session = case.session
    try:
        if kind == "scoped_ai":
            if input_version not in ("v1", "v2"):
                raise AssertionError(f"unsupported input_version: {input_version}")
            return _prepare_scoped_ai(case, session, input_version)
        if kind == "teacher_override":
            if input_version is not None:
                raise AssertionError(
                    f"teacher_override has no input_version: {input_version}"
                )
            return _prepare_teacher_override(case, session)
        raise AssertionError(f"unsupported scenario kind: {kind}")
    finally:
        session.close()


def _assert_plan_restored(session, info: dict) -> dict:
    detail = weekly_plan_service.get_detail(
        session, profile_id=info["profile_id"], plan_id=info["plan_id"]
    )
    assert detail["draft"]["id"] == info["final_draft_id"]
    assert detail["draft"]["version"] == info["final_version"]
    assert detail["draft"]["content_hash"] == info["final_content_hash"]
    assert detail["draft"]["content"] == info["expected_content"]
    assert detail["draft"]["content"]["theme"] == info["expected_theme"]
    assert detail["confirmed"]["id"] == info["confirmation"]["id"]
    assert detail["confirmed"]["snapshot_hash"] == info["confirmation"]["snapshot_hash"]
    assert _history(session, info["plan_id"]) == info["history"]
    confirmations = weekly_plan_service.list_confirmations(
        session, profile_id=info["profile_id"], plan_id=info["plan_id"]
    )["items"]
    assert [item["id"] for item in confirmations] == [info["confirmation"]["id"]]
    confirmation = weekly_plan_service.get_confirmation(
        session, profile_id=info["profile_id"], plan_id=info["plan_id"],
        confirmation_id=info["confirmation"]["id"],
    )
    assert confirmation["confirmation"]["snapshot_hash"] == info["confirmation"]["snapshot_hash"]
    confirmation_row = session.get(
        LocalWeeklyPlanConfirmation, info["confirmation"]["id"], populate_existing=True
    )
    assert confirmation_row is not None
    assert confirmation_row.snapshot_hash == info["confirmation"]["snapshot_hash"]
    assert confirmation_row.facts_hash == info["confirmation"]["facts_hash"]
    assert confirmation["snapshot"]["draft_id"] == info["final_draft_id"]
    assert confirmation["snapshot"]["draft_version"] == info["final_version"]
    assert confirmation["snapshot"]["content"] == info["expected_content"]
    return detail


def _assert_ai_restored(session, info: dict, detail: dict) -> None:
    _assert_inputs_preserved(session, info["inputs"])
    active = ai_task_service.active_task_snapshot(session)
    assert active == info["active_snapshot"]
    assert active["live"] == 0
    assert _weekly_ai_state(session) == info["ai_state"]
    if info["kind"] == "scoped_ai":
        assert info["input_version"] in ("v1", "v2")
        assert (
            detail["draft"]["content"]["outdoor_game_slots"]["free_choice_1"]
            == info["after_slot"]
        )
        for input_key, task_type in (
            ("env_input_id", "weekly_environment_setup"),
            ("mat_input_id", "weekly_materials_generate"),
        ):
            inp = session.get(LocalAIInput, info[input_key], populate_existing=True)
            assert inp is not None, input_key
            assert inp.task_type == task_type
            _assert_side_input_contract(
                inp,
                input_version=info["input_version"],
                before_slot=info["before_slot"],
                after_slot=info["after_slot"],
            )
        game_input = session.get(
            LocalAIInput, info["game_input_id"], populate_existing=True
        )
        assert game_input is not None
        assert game_input.task_type == "weekly_games_select"
        _assert_game_v1_input(game_input)
        for task_id, spec in info["tasks"].items():
            task = ai_task_service.get_task(
                session, task_id, source_kind="weekly_plan",
                weekly_plan_id=info["plan_id"],
            )
            assert task["task_id"] == task_id
            assert task["source_kind"] == "weekly_plan"
            assert task["source_id"] == info["plan_id"]
            assert task["weekly_plan_id"] == info["plan_id"]
            assert task["status"] == spec["status"], (task_id, task["status"])
            assert (
                task["input_summary"]["dependency_hash"]
                == spec["input"]["dependency_hash"]
            )
            source_revision = spec["input"]["source_revision"]
            assert task["input_summary"]["draft_version"] == source_revision
            assert task["input_summary"]["content_version"] == source_revision
            assert task["draft"]["version"] == source_revision
            assert (
                task["draft"]["id"] == spec["input"]["weekly_draft_id"]
            )
            assert (
                task["input_summary"]["create_operation_id"]
                == spec["input"]["create_operation_id"]
            )
            if spec["status"] == "succeeded":
                assert task["execution"] is not None
                assert task["execution"]["id"] == info["execution_id"]
                assert task["candidate_id"] == info["candidate_id"]
            else:
                assert task["execution"] is None
                assert task["candidate_id"] is None
        candidate = weekly_ai_candidates.get_candidate(
            session, profile_id=info["profile_id"], plan_id=info["plan_id"],
            candidate_id=info["candidate_id"],
        )
        assert candidate["candidate_hash"] == info["candidate_hash"]
        assert candidate["task_id"] == info["game_task_id"]
        assert candidate["data"] == info["candidate_data"]
        candidate_row = session.get(
            LocalAICandidate, info["candidate_id"], populate_existing=True
        )
        assert candidate_row is not None
        assert candidate_row.task_id == info["game_task_id"]
        assert candidate_row.candidate_hash == info["candidate_hash"]
        assert candidate_row.schema_version == 1
        assert (
            candidate_row.contract_version == info["candidate_contract_version"]
        )
        assert candidate_row.input_id == info["game_input_id"]
        assert candidate_row.execution_id == info["execution_id"]
        execution = session.get(
            LocalAIExecution, info["execution_id"], populate_existing=True
        )
        assert execution is not None
        assert execution.state == info["execution_state"]
        adoptions = session.scalars(
            select(LocalWeeklyPlanAIAdoption).where(
                LocalWeeklyPlanAIAdoption.weekly_plan_id == info["plan_id"]
            )
        ).all()
        assert len(adoptions) == 1
        adoption = adoptions[0]
        assert adoption.id == info["adoption_id"]
        assert adoption.candidate_id == info["candidate_id"]
        assert adoption.target_key == "games"
        assert adoption.draft_id == info["adoption_draft_id"]
        assert adoption.draft_version == info["adoption_draft_version"]
        assert adoption.before_hash == info["adoption_before_hash"]
        assert adoption.after_hash == info["adoption_after_hash"]
        assert adoption.operation_id == info["adoption_operation_id"]
        operation = weekly_ai_service.get_operation(
            session, profile_id=info["profile_id"], plan_id=info["plan_id"],
            request_id=info["adoption_request_id"],
        )
        assert operation["status"] == "committed"
        assert operation["request_id"] == info["adoption_request_id"]
        assert (
            operation["result"]["operation_id"] == info["adoption_operation_id"]
        )
        assert operation["result"]["request_id"] == info["adoption_request_id"]
        assert operation["result"]["draft"]["id"] == info["adoption_draft_id"]
        assert (
            operation["result"]["draft"]["version"]
            == info["adoption_draft_version"]
        )
        assert (
            operation["result"]["draft"]["content_hash"]
            == info["adoption_draft_hash"]
        )
        _assert_task_never_executed(session, info["env_task_id"])
        _assert_task_never_executed(session, info["mat_task_id"])
    else:
        assert info["ai_state"] == _ZERO_WEEKLY_AI
        slot = detail["draft"]["content"]["outdoor_game_slots"][info["slot_key"]]
        _assert_teacher_override_slot(slot, info["source_identity"], info["override_values"])


def _assert_restored_business(runtime: LocalRuntime, info: dict) -> None:
    session = runtime.session()
    try:
        detail = _assert_plan_restored(session, info)
        _assert_ai_restored(session, info, detail)
    finally:
        session.close()


def _assert_archive_matches(
    case, target: LocalRuntime, info: dict, expected_fp: dict,
    expected_resources: dict,
) -> None:
    assert target.launch_id is None
    assert getattr(target, "ai_executor", None) is None
    _assert_restored_business(target, info)
    _assert_records_equal(
        case.runtime.db_path, target.db_path, f"{info['label']} restored archive"
    )
    restored_fp = database_fingerprint(target.db_path, include_runtime_fields=True)
    assert restored_fp["fingerprint_sha256"] == expected_fp["fingerprint_sha256"]
    assert resource_fingerprint(target.data_dir) == expected_resources


def _roundtrip_local(case, target: LocalRuntime, info: dict) -> None:
    package = _temp_path(case, "local.kgmbackup")
    service = SnapshotService(
        case.runtime, app_version=APP_VERSION, source_identity=SOURCE_IDENTITY
    )
    created = service.create(package, password=None, cancel=threading.Event())
    assert created.verified is True
    assert created.size == package.stat().st_size
    verified = service.verify(package, password=None, cancel=threading.Event())
    try:
        assert verified.manifest["snapshot_id"] == created.snapshot_id
        assert verified.manifest["format_version"] == 1
        assert (
            verified.manifest["database"]["sha256"]
            == created.manifest["database"]["sha256"]
        )
        assert verified.source_revision == verified.target_revision
    finally:
        service.discard_verified(verified)
    core = RestoreCore(target, app_version=APP_VERSION, source_identity=SOURCE_IDENTITY)
    preview = core.preview(
        package, None, operation_id=uuid.uuid4().hex, cancel=threading.Event()
    )
    assert preview.profile_present is True
    assert preview.profile_name == "测试教师"
    prepared = core.prepare(preview, cancel=threading.Event())
    result = core.install(prepared, hooks=_Hooks(), cancel=threading.Event())
    assert result.state == "installed_retired", result
    assert result.old_group_preserved is True
    assert Path(result.protection_display_path).is_file()
    reopened = core.reopen()
    assert reopened.state == "reopened", reopened


def _wait_host(
    host: mh.MaintenanceHost, request_id: str, phases: set[str], *,
    timeout: float = 60.0,
) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        result = host.query({"request_id": request_id})
        if result.get("state") == "found":
            last = result["status"]
            if last["phase"] in phases:
                return last
        time.sleep(0.02)
    raise AssertionError(f"host operation {request_id} did not reach {phases}: {last}")


def _client_factory(state, cert: Path, port: int, endpoint: WebdavEndpoint):
    def factory(actual: WebdavEndpoint):
        assert actual.url == endpoint.url
        assert actual.username == endpoint.username
        return webdav_support.make_client(state, cert, port)

    return factory


def _make_host(
    runtime: LocalRuntime, endpoint: WebdavEndpoint, state, cert: Path, port: int, *,
    work_root: Path, schedule_store,
) -> mh.MaintenanceHost:
    host = mh.MaintenanceHost(
        backup_service=SnapshotService(
            runtime, app_version=APP_VERSION, source_identity=SOURCE_IDENTITY
        ),
        restore_core=RestoreCore(
            runtime, app_version=APP_VERSION, source_identity=SOURCE_IDENTITY
        ),
        hooks=_Hooks(),
        webdav_store=_SyntheticEndpointStore(endpoint),
        webdav_client_factory=_client_factory(state, cert, port, endpoint),
        webdav_work_root=work_root,
        schedule_store=schedule_store,
        webdav_relation_decider=lambda _context: {
            "verdict": "safe_same_source",
            "reason": "roundtrip-fixture-explicit",
        },
    )
    # Explicit relation verdict for this positive roundtrip fixture only;
    # production remains blocked/unknown without a trusted decider.
    host.webdav_list_versions()
    return host


def _roundtrip_webdav(case, target: LocalRuntime, info: dict) -> None:
    server_dir = _temp_path(case, "dav-server")
    server_dir.mkdir()
    with webdav_support.running_server(server_dir) as (state, cert, port):
        endpoint = WebdavEndpoint(
            url=f"https://127.0.0.1:{port}/dav/",
            username=state.username,
            password=state.password,
        )
        source_host_cred = _temp_path(case, "dav-src-cred")
        source_host = _make_host(
            case.runtime, endpoint, state, cert, port,
            work_root=_temp_path(case, "dav-src-work"),
            schedule_store=backup_chain.ScheduleStore(source_host_cred),
        )
        backup_ref = source_host.start_webdav_backup(
            request_id=str(uuid.uuid4()), password=None, explicit_plaintext=True
        )
        backup_status = _wait_host(
            source_host, backup_ref["request_id"], {"completed", "error"}
        )
        assert backup_status["phase"] == "completed", backup_status
        listing = source_host.webdav_list_versions()
        versions = listing["versions"]
        assert len(versions) == 1
        version_name = versions[0]["name"]
        assert backup_chain.safe_remote_name(version_name) == version_name
        assert version_name in backup_status["protection"]["display_text"]
        fingerprint = listing["endpoint_fingerprint"]
        assert mh.MaintenanceHost._endpoint_fingerprint(endpoint) == fingerprint
        series = backup_chain.SeriesStore(source_host_cred).load()
        assert series[f"webdav:{fingerprint}"]["name"] == version_name
        assert series[f"webdav:{fingerprint}"]["kind"] == "full"
        remote_path = state.root / "dav" / version_name
        assert remote_path.is_file()
        assert remote_path.stat().st_size == versions[0]["size"]
        methods = [request["method"] for request in state.requests]
        assert "PUT" in methods and "MOVE" in methods

        target_host_cred = _temp_path(case, "dav-dst-cred")
        target_host = _make_host(
            target, endpoint, state, cert, port,
            work_root=_temp_path(case, "dav-dst-work"),
            schedule_store=backup_chain.ScheduleStore(target_host_cred),
        )
        download_ref = target_host.start_webdav_download(
            request_id=str(uuid.uuid4()), version_name=version_name,
            endpoint_fingerprint=fingerprint,
        )
        download_status = _wait_host(
            target_host, download_ref["request_id"], {"downloaded", "error"}
        )
        assert download_status["phase"] == "downloaded", download_status
        selection = download_status["selection"]
        assert selection["display_name"] == version_name
        assert selection["encrypted"] is False
        verify_ref = target_host.start_restore_verify(
            request_id=str(uuid.uuid4()), selection_id=selection["selection_id"],
            password=None,
        )
        verify_status = _wait_host(
            target_host, verify_ref["request_id"], {"preview", "error"}
        )
        assert verify_status["phase"] == "preview", verify_status
        assert verify_status["preview"]["profile_present"] is True
        confirm_request_id = str(uuid.uuid4())
        target_host.confirm_restore(
            request_id=confirm_request_id,
            operation_id=verify_ref["operation_id"],
            generation=verify_ref["generation"],
            confirmation_token=verify_status["preview"]["preview_id"],
        )
        final_status = _wait_host(
            target_host, confirm_request_id, {"completed", "error"}
        )
        assert final_status["phase"] == "completed", final_status
        assert final_status["reopened"] is True
        assert "GET" in [request["method"] for request in state.requests]


@pytest.mark.parametrize(
    ("kind", "input_version"),
    [
        pytest.param("scoped_ai", "v1", id="scoped_ai-v1"),
        pytest.param("scoped_ai", "v2", id="scoped_ai-v2"),
        pytest.param("teacher_override", None, id="teacher_override"),
    ],
)
@pytest.mark.parametrize("transport", ["local", "webdav"])
def test_weekly_history_roundtrip(
    transport: str, kind: str, input_version: str | None
) -> None:
    with _weekly_case() as case:
        info = _prepare_scenario(case, kind, input_version)
        expected_fp = database_fingerprint(
            case.runtime.db_path, include_runtime_fields=True
        )
        expected_resources = resource_fingerprint(case.runtime.data_dir)
        target_name = "local-target" if transport == "local" else "dav-target"
        target = case.make_runtime(
            data_dir=_temp_path(case, target_name),
            credential_root=case.runtime.credential_root,
        )
        if transport == "local":
            _roundtrip_local(case, target, info)
        else:
            _roundtrip_webdav(case, target, info)
        _assert_archive_matches(case, target, info, expected_fp, expected_resources)
        assert (
            database_fingerprint(case.runtime.db_path, include_runtime_fields=True)[
                "fingerprint_sha256"
            ]
            == expected_fp["fingerprint_sha256"]
        )
        assert resource_fingerprint(case.runtime.data_dir) == expected_resources


def _drop_scoped_evidence(body: dict) -> None:
    body["ai_provenance"].pop("game_scopes", None)


def _tamper_daily_source(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT id, adopted_content FROM local_daily_plan_contents "
            "ORDER BY version DESC, id DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        adopted = json.loads(row[1])
        changed = False
        for group in adopted.get("morning_games") or []:
            if group.get("group_kind") == "free_choice":
                group["guidance_points"] = "被篡改的日计划指导"
                changed = True
        assert changed
        connection.execute(
            "UPDATE local_daily_plan_contents SET adopted_content=? WHERE id=?",
            (json.dumps(adopted, ensure_ascii=False), row[0]),
        )
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize("input_version", ["v1", "v2"])
@pytest.mark.parametrize("tamper", ["archive", "source"])
def test_tampered_archive_is_rejected_without_upload_or_chain_advance(
    tamper: str, input_version: str
) -> None:
    with _weekly_case() as case:
        _prepare_scenario(case, "scoped_ai", input_version)
        data_dir = _temp_path(case, "neg-data")
        data_dir.mkdir()
        db_file = data_dir / "kindergarten.db"
        _copy_sqlite(case.runtime.db_path, db_file)
        if tamper == "archive":
            case._tamper_latest_content(db_file, _drop_scoped_evidence)
        elif tamper == "source":
            _tamper_daily_source(db_file)
        else:
            raise AssertionError(f"unsupported tamper: {tamper}")
        tampered = case.make_runtime(
            data_dir=data_dir, credential_root=_temp_path(case, "neg-cred")
        )
        package = _temp_path(case, "rejected.kgmbackup")
        with pytest.raises(backup_validate.BackupValidationError) as caught:
            SnapshotService(
                tampered, app_version=APP_VERSION, source_identity=SOURCE_IDENTITY
            ).create(package, password=None, cancel=threading.Event())
        assert caught.value.code == "BACKUP_DB_LOGICAL_INVALID"
        assert not package.exists()

        server_dir = _temp_path(case, "neg-dav")
        server_dir.mkdir()
        with webdav_support.running_server(server_dir) as (state, cert, port):
            endpoint = WebdavEndpoint(
                url=f"https://127.0.0.1:{port}/dav/",
                username=state.username,
                password=state.password,
            )
            host_cred = _temp_path(case, "neg-host-cred")
            host = _make_host(
                tampered, endpoint, state, cert, port,
                work_root=_temp_path(case, "neg-work"),
                schedule_store=backup_chain.ScheduleStore(host_cred),
            )
            webdav_ref = host.start_webdav_backup(
                request_id=str(uuid.uuid4()), password=None, explicit_plaintext=True
            )
            webdav_status = _wait_host(
                host, webdav_ref["request_id"], {"completed", "error"}
            )
            assert webdav_status["phase"] == "error", webdav_status
            assert webdav_status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
            assert webdav_status["error"]["committed"] is False
            assert not any(
                request["method"] in {"PUT", "MOVE"} for request in state.requests
            )
            assert list((state.root / "dav").iterdir()) == []
            assert backup_chain.SeriesStore(host_cred).load() == {}

            local_name = "rejected-local.kgmbackup"
            local_path = _temp_path(case, local_name)
            target = host.register_target(local_path, local_name)
            local_ref = host.start_backup(
                request_id=str(uuid.uuid4()), target_id=target["target_id"],
                password=None, explicit_plaintext=True,
            )
            local_status = _wait_host(
                host, local_ref["request_id"], {"completed", "error"}
            )
            assert local_status["phase"] == "error", local_status
            assert local_status["error"]["code"] == "BACKUP_DB_LOGICAL_INVALID"
            assert local_status["error"]["committed"] is False
            assert not local_path.exists()
            assert backup_chain.SeriesStore(host_cred).load() == {}
