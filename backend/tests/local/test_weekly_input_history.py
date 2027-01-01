"""Synthetic weekly AI input daily-content history validation tests."""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import date
from unittest import mock

import pytest
from sqlalchemy import select

from app.local import (
    ai_config_service,
    ai_task_service,
    daily_plan_service,
    profile_service,
    weekly_ai_adoption,
    weekly_ai_candidates,
    weekly_ai_contracts as contracts,
    weekly_ai_inputs as inputs,
    weekly_ai_service,
    weekly_materials,
    weekly_plan_content as w,
    weekly_plan_service,
)
from app.local.errors import LocalStorageError
from app.local.models import (
    LocalAICandidate,
    LocalAIExecution,
    LocalAIInput,
    LocalAITask,
    LocalProfile,
    LocalSettings,
    LocalTerm,
    LocalWeeklyPlan,
    LocalWeeklyPlanContent,
)
from app.local.normalize import normalize_initialization
from app.local.tx import begin_immediate
from tests.local.support import LocalTestCase
from tests.local.test_weekly_saved_backup import (
    WeeklyAIServiceFixture,
    _assert_backup_rejected,
    _assert_backup_valid,
    _backup_copy,
    _create_task,
    _select_and_edit_daily,
    _update_input_dependencies,
)
from tests.local.weekly_ai_fake_transport import (
    make_raw,
    make_snapshot,
    selector,
    source_candidate,
)


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _adopted_from_day(day: dict) -> dict:
    adopted: dict = {
        "morning_games": copy.deepcopy(day["morning_groups"]),
        "post_group_games": copy.deepcopy(day["post_group_groups"]),
    }
    source = day["source"]
    if source is not None:
        adopted["morning_talk"] = {"topic": source.get("morning_talk_topic")}
        adopted["group_activity"] = {
            "theme": source.get("group_activity_theme"),
            "objectives": "活动目标",
            "process": "活动过程",
        }
    return adopted


def _history_fixture() -> tuple[dict, dict, dict]:
    snapshot = make_snapshot()
    for day in snapshot["days"]:
        if day["source"] is not None:
            day["source"]["content_hash"] = _digest(_adopted_from_day(day))
    daily_contents: dict[tuple[str, str], dict] = {}
    for day in snapshot["days"]:
        source = day["source"]
        if source is None:
            continue
        adopted = _adopted_from_day(day)
        daily_contents[(source["daily_plan_id"], source["content_id"])] = {
            "version": source["content_version"],
            "adopted": adopted,
            "hash": _digest(adopted),
            "profile_id": snapshot["profile_id"],
            "class_id": snapshot["class_id"],
            "term_id": snapshot["term_id"],
            "plan_date": day["date"],
        }
    content = w.apply_patch(
        w.new_content(snapshot),
        {
            "outdoor_game_slots": {
                "collective_1": selector(source_candidate(snapshot, "collective")),
                "free_choice_1": selector(source_candidate(snapshot, "free_choice")),
            },
            "focus_area": selector(source_candidate(snapshot, "focus")),
        },
        snapshot,
    )
    return snapshot, content, daily_contents


def _teacher_edited_content(snapshot: dict, content: dict) -> dict:
    return w.apply_patch(
        content,
        {
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "name": "教师改名",
                    "shared_objectives": "教师改目标",
                    "guidance_points": "教师指导",
                    "focus_guidance": "教师重点",
                },
                "free_choice_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "教师改自选目标",
                },
            },
            "focus_area": {
                "source_kind": "teacher_override",
                "context_kind": "outdoor",
                "area": "教师改区域",
                "name": "教师改重点",
                "objectives": "教师目标",
                "guidance": "教师指导",
                "support_strategy": "教师支持",
            },
        },
        snapshot,
    )


def _followed_deterministic_content(content: dict) -> dict:
    followed = copy.deepcopy(content)
    new_hash = "b" * 64
    for day in followed["deterministic"]:
        source = day["source"]
        if day["date"] == "2026-09-07" and source is not None:
            source.update(
                content_id="content-1-v2",
                content_version=2,
                content_hash=new_hash,
            )
    for source in followed["source_manifest"]["sources"]:
        if source["date"] == "2026-09-07":
            source.update(
                content_id="content-1-v2",
                content_version=2,
                content_hash=new_hash,
            )
    return w.validate_content(followed)


def _bind_history_hash(
    content: dict,
    *,
    content_id: str,
    new_hash: str,
) -> dict:
    frozen = copy.deepcopy(content)
    for day in frozen["deterministic"]:
        source = day["source"]
        if source is not None and source["content_id"] == content_id:
            source["content_hash"] = new_hash
    for source in frozen["source_manifest"]["sources"]:
        if source["content_id"] == content_id:
            source["content_hash"] = new_hash
    for slot in frozen["outdoor_game_slots"].values():
        if slot is not None and slot.get("source_kind") == "daily_plan":
            if slot["content_id"] == content_id:
                slot["content_hash"] = new_hash
    focus = frozen["focus_area"]
    if focus is not None and focus.get("source_kind") == "daily_plan":
        if focus["content_id"] == content_id:
            focus["content_hash"] = new_hash
    return w.validate_content(frozen)


@pytest.mark.parametrize(
    "task_type", ["weekly_environment_setup", "weekly_materials_generate"]
)
def test_history_rebuilds_original_daily_values_for_teacher_edited_draft(task_type):
    snapshot, content, daily_contents = _history_fixture()
    edited = _teacher_edited_content(snapshot, content)
    raw = make_raw(snapshot, edited)
    projection = inputs.project_weekly_input(
        task_type, raw, edited, input_schema_version=1
    )

    selected = projection.dependencies["selected"]
    collective = selected["outdoor_game_slots"]["collective_1"]["value"]
    free_choice = selected["outdoor_game_slots"]["free_choice_1"]["value"]
    focus = selected["focus_area"]["value"]
    assert collective["name"] == "跳圈圈"
    assert collective["shared_objectives"] == "共同目标"
    assert collective["guidance_points"] == "指导"
    assert collective["focus_guidance"] == "重点指导"
    assert free_choice["name"] == "滚球"
    assert free_choice["shared_objectives"] == "共同目标"
    assert focus["name"] == "建构区游戏"
    assert focus["context_kind"] == "area"
    assert focus["area"] == "建构区"
    assert focus["objectives"] == "区域目标"
    assert focus["guidance"] == "区域指导"
    assert focus["support_strategy"] == "支持策略"

    # Absent history keeps the original strict frozen-display behavior.
    with pytest.raises(contracts.WeeklyAIContractError) as absent:
        inputs.validate_stored_weekly_input(
            task_type,
            projection.payload,
            projection.dependencies,
            edited,
            plan_identity=projection.server_manifest["plan"],
        )
    assert absent.value.code == "WEEKLY_AI_INPUT_INVALID"
    assert absent.value.field_path == "dependencies.selected"

    validated = inputs.validate_stored_weekly_input(
        task_type,
        projection.payload,
        projection.dependencies,
        edited,
        plan_identity=projection.server_manifest["plan"],
        daily_contents=daily_contents,
    )
    assert validated.payload == projection.payload
    assert validated.dependencies == projection.dependencies
    assert validated.dependency_hash == projection.dependency_hash
    assert validated.target_hashes == projection.target_hashes
    assert validated.server_manifest == projection.server_manifest


def _history_failure(
    task_type: str,
    content: dict,
    projection,
    daily_contents: object,
) -> contracts.WeeklyAIContractError:
    with pytest.raises(contracts.WeeklyAIContractError) as exc_info:
        inputs.validate_stored_weekly_input(
            task_type,
            projection.payload,
            projection.dependencies,
            content,
            plan_identity=projection.server_manifest["plan"],
            daily_contents=daily_contents,
        )
    assert exc_info.value.code == "WEEKLY_AI_INPUT_INVALID"
    return exc_info.value


@pytest.mark.parametrize(
    "task_type", ["weekly_environment_setup", "weekly_materials_generate"]
)
@pytest.mark.parametrize(
    "mutation",
    [
        "missing_row",
        "missing_key",
        "wrong_profile",
        "wrong_class",
        "wrong_term",
        "outside_week",
        "wrong_week_day",
        "wrong_version",
        "wrong_row_hash",
        "adopted_hash_mismatch",
        "wrong_type",
    ],
)
def test_history_rejects_untrusted_daily_rows(task_type, mutation):
    snapshot, content, daily_contents = _history_fixture()
    edited = _teacher_edited_content(snapshot, content)
    projection = inputs.project_weekly_input(
        task_type, make_raw(snapshot, edited), edited, input_schema_version=1
    )
    key = ("plan-1", "content-1")
    broken: object
    if mutation == "wrong_type":
        broken = []
    else:
        broken = copy.deepcopy(daily_contents)
        row = broken[key]
        if mutation == "missing_row":
            broken.pop(key)
        elif mutation == "missing_key":
            row.pop("term_id")
        elif mutation == "wrong_profile":
            row["profile_id"] = "other-profile"
        elif mutation == "wrong_class":
            row["class_id"] = "other-class"
        elif mutation == "wrong_term":
            row["term_id"] = "other-term"
        elif mutation == "outside_week":
            row["plan_date"] = "2026-09-21"
        elif mutation == "wrong_week_day":
            row["plan_date"] = "2026-09-08"
        elif mutation == "wrong_version":
            row["version"] = 2
        elif mutation == "wrong_row_hash":
            row["hash"] = "f" * 64
        elif mutation == "adopted_hash_mismatch":
            row["adopted"]["morning_games"][0]["shared_objectives"] = "篡改目标"
    _history_failure(task_type, edited, projection, broken)


def test_history_rejects_wrong_group_kind_for_selected_morning_slot():
    snapshot, content, daily_contents = _history_fixture()
    key = ("plan-1", "content-1")
    broken = copy.deepcopy(daily_contents)
    adopted = broken[key]["adopted"]
    group = next(
        group
        for group in adopted["morning_games"]
        if group["group_id"] == "g-col-1"
    )
    group["group_kind"] = "free_choice"
    new_hash = _digest(adopted)
    broken[key]["adopted"] = adopted
    broken[key]["hash"] = new_hash
    frozen = _bind_history_hash(content, content_id="content-1", new_hash=new_hash)
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs._historical_selected_basis(frozen, "small", broken)


def test_history_rejects_missing_selected_game_id():
    snapshot, content, daily_contents = _history_fixture()
    key = ("plan-1", "content-1")
    broken = copy.deepcopy(daily_contents)
    adopted = broken[key]["adopted"]
    group = next(
        group
        for group in adopted["morning_games"]
        if group["group_id"] == "g-col-1"
    )
    group["games"] = [
        game for game in group["games"] if game["game_id"] != "game-col-1"
    ]
    new_hash = _digest(adopted)
    broken[key]["adopted"] = adopted
    broken[key]["hash"] = new_hash
    frozen = _bind_history_hash(content, content_id="content-1", new_hash=new_hash)
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs._historical_selected_basis(frozen, "small", broken)


def test_history_rejects_tampered_selected_payload_reference_and_handle_date():
    snapshot, content, daily_contents = _history_fixture()
    edited = _teacher_edited_content(snapshot, content)
    projection = inputs.project_weekly_input(
        "weekly_environment_setup",
        make_raw(snapshot, edited),
        edited,
        input_schema_version=1,
    )

    forged_selected = copy.deepcopy(projection.dependencies)
    forged_selected["selected"]["outdoor_game_slots"]["collective_1"]["value"][
        "shared_objectives"
    ] = "伪造目标"
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            projection.payload,
            forged_selected,
            edited,
            plan_identity=projection.server_manifest["plan"],
            daily_contents=daily_contents,
        )

    forged_handle = copy.deepcopy(projection.dependencies)
    handles = forged_handle["_server_manifest"]["handles"]
    handle = next(
        key
        for key, source in handles.items()
        if source["kind"] == "morning_game"
        and source["group_id"] == "g-col-1"
        and source["game_id"] == "game-col-1"
    )
    handles[handle]["date"] = "2026-09-08"
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            projection.payload,
            forged_handle,
            edited,
            plan_identity=projection.server_manifest["plan"],
            daily_contents=daily_contents,
        )

    forged_hash_handle = copy.deepcopy(projection.dependencies)
    forged_hash_handle["_server_manifest"]["handles"][handle][
        "content_hash"
    ] = "f" * 64
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            projection.payload,
            forged_hash_handle,
            edited,
            plan_identity=projection.server_manifest["plan"],
            daily_contents=daily_contents,
        )


@pytest.mark.parametrize(
    "task_type", ["weekly_environment_setup", "weekly_materials_generate"]
)
def test_followed_deterministic_source_keeps_older_selected_daily_game(task_type):
    snapshot, content, daily_contents = _history_fixture()
    frozen = _followed_deterministic_content(content)
    assert frozen["deterministic"][0]["source"]["content_version"] == 2
    assert frozen["outdoor_game_slots"]["collective_1"]["content_version"] == 1
    projection = inputs.project_weekly_input(
        task_type, make_raw(snapshot, frozen), frozen
    )
    validated = inputs.validate_stored_weekly_input(
        task_type,
        projection.payload,
        projection.dependencies,
        frozen,
        plan_identity=projection.server_manifest["plan"],
        daily_contents=daily_contents,
    )
    assert validated.payload == projection.payload
    assert validated.dependencies == projection.dependencies
    assert validated.dependency_hash == projection.dependency_hash


@pytest.mark.parametrize(
    "task_type", ["weekly_environment_setup", "weekly_materials_generate"]
)
@pytest.mark.parametrize("plan_date", ["2026-09-08", "2026-09-21"])
def test_followed_deterministic_source_rejects_wrong_history_date(
    task_type, plan_date
):
    snapshot, content, daily_contents = _history_fixture()
    frozen = _followed_deterministic_content(content)
    projection = inputs.project_weekly_input(
        task_type, make_raw(snapshot, frozen), frozen
    )
    broken = copy.deepcopy(daily_contents)
    broken[("plan-1", "content-1")]["plan_date"] = plan_date
    _history_failure(task_type, frozen, projection, broken)


def _partial_edited_content(snapshot: dict, content: dict) -> dict:
    return w.apply_patch(
        content,
        {
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "教师改目标",
                }
            },
            "focus_area": {
                "source_kind": "teacher_override",
                "objectives": "教师区域目标",
            },
        },
        snapshot,
    )


@pytest.mark.parametrize(
    "task_type", ["weekly_environment_setup", "weekly_materials_generate"]
)
def test_auto_v2_uses_saved_text_for_changed_items_only(task_type):
    snapshot, content, daily_contents = _history_fixture()
    edited = _partial_edited_content(snapshot, content)
    raw = make_raw(snapshot, edited)
    projection = inputs.project_weekly_input(task_type, raw, edited)

    manifest = projection.server_manifest
    assert manifest["schema_version"] == 2
    assert projection.payload["schema_version"] == 1
    assert projection.dependencies["schema_version"] == 1
    saved_basis = weekly_materials.build_selected_basis(
        grade=snapshot["header"]["grade"], content=edited
    )
    assert projection.dependencies["selected"] == saved_basis
    assert "date" not in projection.dependencies["selected"]["outdoor_game_slots"][
        "collective_1"
    ]["value"]

    selection = projection.payload["selection"]
    collective = selection["outdoor_game_slots"]["collective_1"]
    assert collective["origin"] == "weekly_saved"
    assert collective["source_handle"].startswith("w")
    collective_handle = manifest["handles"][collective["source_handle"]]
    assert collective_handle["kind"] == "weekly_morning_game"
    assert collective_handle["date"] == "2026-09-07"
    assert collective_handle["group_kind"] == "collective"
    assert collective_handle["name"] == "跳圈圈"
    assert collective_handle["shared_objectives"] == "教师改目标"
    assert collective_handle["content_hash"] == raw["days"][0]["source"]["content_hash"]

    free_choice = selection["outdoor_game_slots"]["free_choice_1"]
    assert free_choice["origin"] == "daily_plan"
    assert free_choice["source_handle"].startswith("m")
    free_handle = manifest["handles"][free_choice["source_handle"]]
    assert free_handle["kind"] == "morning_game"
    assert free_handle["shared_objectives"] == "共同目标"

    focus = selection["focus_area"]
    assert focus["origin"] == "weekly_saved"
    assert focus["source_handle"].startswith("q")
    focus_handle = manifest["handles"][focus["source_handle"]]
    assert focus_handle["kind"] == "weekly_post_group_game"
    assert focus_handle["date"] == "2026-09-07"
    assert focus_handle["objectives"] == "教师区域目标"
    assert focus_handle["support_strategy"] == "支持策略"

    validated = inputs.validate_stored_weekly_input(
        task_type,
        projection.payload,
        projection.dependencies,
        edited,
        plan_identity=manifest["plan"],
        daily_contents=daily_contents,
        input_schema_version=2,
    )
    assert validated.payload == projection.payload
    assert validated.dependencies == projection.dependencies
    assert validated.dependency_hash == projection.dependency_hash

    forced_v1 = inputs.project_weekly_input(
        task_type, raw, edited, input_schema_version=1
    )
    assert forced_v1.server_manifest["schema_version"] == 1
    assert forced_v1.dependencies["selected"]["outdoor_game_slots"][
        "collective_1"
    ]["value"]["shared_objectives"] == "共同目标"
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs.validate_stored_weekly_input(
            task_type,
            projection.payload,
            projection.dependencies,
            edited,
            plan_identity=manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=1,
        )
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs.validate_stored_weekly_input(
            task_type,
            forced_v1.payload,
            forced_v1.dependencies,
            edited,
            plan_identity=forced_v1.server_manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=2,
        )


def test_auto_v2_rejects_wrong_version_kind_date_text_and_rehashed_mismatch():
    snapshot, content, daily_contents = _history_fixture()
    edited = _partial_edited_content(snapshot, content)
    raw = make_raw(snapshot, edited)
    projection = inputs.project_weekly_input(
        "weekly_environment_setup", raw, edited
    )
    manifest = projection.server_manifest
    selection = projection.payload["selection"]
    collective_handle = selection["outdoor_game_slots"]["collective_1"][
        "source_handle"
    ]
    focus_handle = selection["focus_area"]["source_handle"]
    assert manifest["handles"][collective_handle]["kind"] == "weekly_morning_game"
    assert manifest["handles"][focus_handle]["kind"] == "weekly_post_group_game"

    def reject(dependencies, *, input_schema_version=2, payload=None):
        with pytest.raises(contracts.WeeklyAIContractError) as exc_info:
            inputs.validate_stored_weekly_input(
                "weekly_environment_setup",
                projection.payload if payload is None else payload,
                dependencies,
                edited,
                plan_identity=manifest["plan"],
                daily_contents=daily_contents,
                input_schema_version=input_schema_version,
            )
        assert exc_info.value.code == "WEEKLY_AI_INPUT_INVALID"

    for bad_version in (True, 3, "2", 2.0):
        reject(projection.dependencies, input_schema_version=bad_version)
    reject(projection.dependencies, input_schema_version=1)
    for bad_daily in (None, {}):
        with pytest.raises(contracts.WeeklyAIContractError):
            inputs.validate_stored_weekly_input(
                "weekly_environment_setup",
                projection.payload,
                projection.dependencies,
                edited,
                plan_identity=manifest["plan"],
                daily_contents=bad_daily,
                input_schema_version=2,
            )
    for bad_kwargs in (
        {"input_schema_version": True},
        {"input_schema_version": 3},
    ):
        with pytest.raises(contracts.WeeklyAIContractError):
            inputs.project_weekly_input(
                "weekly_environment_setup", raw, edited, **bad_kwargs
            )
    with pytest.raises(contracts.WeeklyAIContractError):
        inputs.project_weekly_input(
            "weekly_games_select", raw, edited, input_schema_version=2
        )

    def mutate_handle(mutator):
        deps = copy.deepcopy(projection.dependencies)
        mutator(deps["_server_manifest"]["handles"][collective_handle])
        return deps

    cases = [
        mutate_handle(lambda entry: entry.update({"date": "2026-09-08"})),
        mutate_handle(lambda entry: entry.update({"content_hash": "f" * 64})),
        mutate_handle(lambda entry: entry.update({"group_id": "g-free-1"})),
        mutate_handle(lambda entry: entry.update({"shared_objectives": "伪造"})),
        mutate_handle(lambda entry: entry.update({"kind": "morning_game"})),
    ]
    wrong_selected = copy.deepcopy(projection.dependencies)
    wrong_selected["selected"]["outdoor_game_slots"]["collective_1"]["value"][
        "shared_objectives"
    ] = "篡改周稿"
    assert inputs.dependency_hash(wrong_selected) != projection.dependency_hash
    cases.append(wrong_selected)
    for changed in cases:
        reject(changed)

    # Only blank/NULL normalization differences must stay V1.
    blank_snapshot = make_snapshot()
    for group in blank_snapshot["days"][0]["morning_groups"]:
        if group["group_kind"] == "free_choice":
            group["shared_objectives"] = ""
    blank_content = w.apply_patch(
        w.new_content(blank_snapshot),
        {
            "outdoor_game_slots": {
                "free_choice_1": selector(
                    source_candidate(blank_snapshot, "free_choice")
                )
            }
        },
        blank_snapshot,
    )
    blank_edited = w.apply_patch(
        blank_content,
        {
            "outdoor_game_slots": {
                "free_choice_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "   ",
                }
            }
        },
        blank_snapshot,
    )
    blank_projection = inputs.project_weekly_input(
        "weekly_environment_setup",
        make_raw(blank_snapshot, blank_edited),
        blank_edited,
    )
    assert blank_projection.server_manifest["schema_version"] == 1


@pytest.mark.parametrize(
    "task_type", ["weekly_environment_setup", "weekly_materials_generate"]
)
def test_auto_v2_treats_saved_focus_context_kind_as_editable(task_type):
    snapshot, content, daily_contents = _history_fixture()
    edited = w.apply_patch(
        content,
        {
            "focus_area": {
                "source_kind": "teacher_override",
                "context_kind": "outdoor",
            }
        },
        snapshot,
    )
    projection = inputs.project_weekly_input(
        task_type, make_raw(snapshot, edited), edited
    )
    manifest = projection.server_manifest
    assert manifest["schema_version"] == 2
    focus = projection.payload["selection"]["focus_area"]
    assert focus["origin"] == "weekly_saved"
    assert focus["context_kind"] == "outdoor"
    handle = manifest["handles"][focus["source_handle"]]
    assert handle["kind"] == "weekly_post_group_game"
    assert handle["context_kind"] == "outdoor"
    validated = inputs.validate_stored_weekly_input(
        task_type,
        projection.payload,
        projection.dependencies,
        edited,
        plan_identity=manifest["plan"],
        daily_contents=daily_contents,
        input_schema_version=2,
    )
    assert validated.dependency_hash == projection.dependency_hash


def _multi_day_materials_v2() -> tuple[dict, dict, dict, dict, object]:
    snapshot, content, daily_contents = _history_fixture()
    edited = _partial_edited_content(snapshot, content)
    raw = make_raw(snapshot, edited)
    projection = inputs.project_weekly_input(
        "weekly_materials_generate", raw, edited
    )
    assert projection.server_manifest["schema_version"] == 2
    return snapshot, edited, raw, daily_contents, projection


def test_auto_v2_treats_nonblank_whitespace_difference_as_change():
    snapshot, content, _daily_contents = _history_fixture()
    edited = w.apply_patch(
        content,
        {
            "outdoor_game_slots": {
                "free_choice_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "共同目标 ",
                }
            }
        },
        snapshot,
    )
    projection = inputs.project_weekly_input(
        "weekly_environment_setup",
        make_raw(snapshot, edited),
        edited,
    )
    assert projection.server_manifest["schema_version"] == 2
    handle = projection.payload["selection"]["outdoor_game_slots"][
        "free_choice_1"
    ]["source_handle"]
    assert projection.server_manifest["handles"][handle][
        "shared_objectives"
    ] == "共同目标 "


def test_v2_materials_validates_trusted_daily_originals_for_all_days():
    _snapshot, edited, _raw, daily_contents, projection = _multi_day_materials_v2()
    daily_sources = {
        item["date"]: item for item in projection.dependencies["daily_sources"]
    }
    assert set(daily_sources) >= {"2026-09-07", "2026-09-08"}
    # The second day's games were not selected into any weekly slot, but its
    # daily original text is still projected and must be trusted history.
    assert daily_sources["2026-09-07"]["morning_talk_topic"] == "晨谈1"
    assert daily_sources["2026-09-07"]["group_activity_theme"] == "活动1"
    assert daily_sources["2026-09-07"]["group_activity_objectives"] == "活动目标"
    assert daily_sources["2026-09-07"]["group_activity_process"] == "活动过程"
    assert daily_sources["2026-09-08"]["morning_talk_topic"] == "晨谈2"
    assert daily_sources["2026-09-08"]["group_activity_theme"] == "活动2"
    assert daily_sources["2026-09-08"]["group_activity_objectives"] == "活动目标"
    assert daily_sources["2026-09-08"]["group_activity_process"] == "活动过程"
    week_days = {
        item["date"]: item for item in projection.payload["week_days"]
    }
    assert week_days["2026-09-07"]["group_activity_theme"] == "活动1"
    assert week_days["2026-09-08"]["morning_talk_topic"] == "晨谈2"
    validated = inputs.validate_stored_weekly_input(
        "weekly_materials_generate",
        projection.payload,
        projection.dependencies,
        edited,
        plan_identity=projection.server_manifest["plan"],
        daily_contents=daily_contents,
        input_schema_version=2,
    )
    assert validated.dependency_hash == projection.dependency_hash
    assert validated.payload == projection.payload

    missing_unselected = copy.deepcopy(daily_contents)
    missing_unselected.pop(("plan-2", "content-2"))
    with pytest.raises(contracts.WeeklyAIContractError) as missing:
        inputs.validate_stored_weekly_input(
            "weekly_materials_generate",
            projection.payload,
            projection.dependencies,
            edited,
            plan_identity=projection.server_manifest["plan"],
            daily_contents=missing_unselected,
            input_schema_version=2,
        )
    assert missing.value.code == "WEEKLY_AI_INPUT_INVALID"


def test_v2_materials_teacher_only_day_uses_frozen_draft_without_history():
    snapshot, content, daily_contents = _history_fixture()
    content = w.apply_patch(
        content,
        {
            "deterministic_overrides": {
                "2026-09-10": {
                    "morning_talk_topic": "手填晨谈",
                    "group_activity_theme": "手填活动",
                }
            },
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "教师改目标",
                }
            },
        },
        snapshot,
    )
    raw = make_raw(snapshot, content)
    projection = inputs.project_weekly_input(
        "weekly_materials_generate", raw, content
    )
    assert projection.server_manifest["schema_version"] == 2
    by_date = {
        item["date"]: item for item in projection.dependencies["daily_sources"]
    }
    assert by_date["2026-09-10"]["daily_plan_id"] is None
    assert by_date["2026-09-10"]["teacher_entered"] == {
        "morning_talk_topic": "手填晨谈",
        "group_activity_theme": "手填活动",
    }
    validated = inputs.validate_stored_weekly_input(
        "weekly_materials_generate",
        projection.payload,
        projection.dependencies,
        content,
        plan_identity=projection.server_manifest["plan"],
        daily_contents=daily_contents,
        input_schema_version=2,
    )
    assert validated.dependency_hash == projection.dependency_hash

    forged = copy.deepcopy(projection.dependencies)
    entry = next(
        item
        for item in forged["daily_sources"]
        if item["date"] == "2026-09-10"
    )
    entry["teacher_entered"]["morning_talk_topic"] = "篡改手填"
    with pytest.raises(contracts.WeeklyAIContractError) as caught:
        inputs.validate_stored_weekly_input(
            "weekly_materials_generate",
            projection.payload,
            forged,
            content,
            plan_identity=projection.server_manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=2,
        )
    assert caught.value.code == "WEEKLY_AI_INPUT_INVALID"


def test_v2_materials_rejects_tampered_daily_originals_and_rehashed_history():
    _snapshot, edited, _raw, daily_contents, projection = _multi_day_materials_v2()

    def reject(
        dependencies: object = None,
        *,
        history: object = daily_contents,
    ) -> None:
        with pytest.raises(contracts.WeeklyAIContractError) as exc_info:
            inputs.validate_stored_weekly_input(
                "weekly_materials_generate",
                projection.payload,
                projection.dependencies if dependencies is None else dependencies,
                edited,
                plan_identity=projection.server_manifest["plan"],
                daily_contents=history,
                input_schema_version=2,
            )
        assert exc_info.value.code == "WEEKLY_AI_INPUT_INVALID"

    def mutate(index: int, field: str, value: object) -> dict:
        deps = copy.deepcopy(projection.dependencies)
        target = deps["daily_sources"][index]
        target[field] = value
        assert inputs.dependency_hash(deps) != projection.dependency_hash
        return deps

    # The vulnerable path was a stored daily_sources override compared with
    # itself: changing only group_activity_process and recomputing the hash
    # must now fail, including the unselected second day.
    reject(mutate(1, "group_activity_process", "篡改过程"))
    reject(mutate(0, "group_activity_process", "篡改过程"))
    for field, value in (
        ("group_activity_objectives", "篡改目标"),
        ("morning_talk_topic", "篡改晨谈"),
        ("group_activity_theme", "篡改主题"),
        ("day_state", "rest"),
        ("date", "2026-09-09"),
        ("content_version", 2),
        ("content_hash", "f" * 64),
    ):
        reject(mutate(1, field, value))

    broken = copy.deepcopy(daily_contents)
    key = ("plan-2", "content-2")
    broken[key]["adopted"]["group_activity"]["process"] = "篡改历史过程"
    broken[key]["hash"] = _digest(broken[key]["adopted"])
    reject(history=broken)
    for field, value in (
        ("profile_id", "other-profile"),
        ("class_id", "other-class"),
        ("term_id", "other-term"),
        ("plan_date", "2026-09-09"),
        ("version", 2),
        ("hash", "f" * 64),
    ):
        broken = copy.deepcopy(daily_contents)
        broken[key][field] = value
        reject(history=broken)


def _adopt_material_facts(snapshot, content, projection, *, items=None):
    if items is None:
        items = [
            {"text": "彩纸", "origin": "suggested", "evidence_refs": []}
        ]
    candidate_value = {"items": items}
    business = inputs.build_business_dependency_view(projection.dependencies)
    basis = {
        key: business[key]
        for key in (
            "schema_version",
            "target",
            "grade",
            "theme",
            "manual_text",
            "daily_sources",
            "selected",
            "config",
            "calendar",
        )
    }
    return w.apply_weekly_ai_adoption(
        content,
        target="materials",
        candidate_value=candidate_value,
        adoption={
            "candidate_id": "candidate-1",
            "candidate_hash": contracts.candidate_hash(candidate_value),
            "input_id": "input-1",
            "execution_id": "execution-1",
            "contract_version": 1,
            "dependency_hash": projection.dependency_hash,
            "adopter_profile_id": "profile-1",
            "adopted_draft_id": "draft-2",
            "adopted_draft_version": 2,
            "adopted_at": "2026-11-03T00:00:00+00:00",
        },
        basis=basis,
        server_manifest=projection.server_manifest,
    )


def test_materials_facts_v1_checks_current_raw_and_later_weekly_text():
    snapshot, content, _daily_contents = _history_fixture()
    raw = make_raw(snapshot, content)
    projection = inputs.project_weekly_input(
        "weekly_materials_generate", raw, content
    )
    assert projection.server_manifest["schema_version"] == 1
    adopted = _adopt_material_facts(snapshot, content, projection)
    assert (
        inputs.build_ai_facts(adopted, make_raw(snapshot, adopted))[
            "stale_sources"
        ]
        == []
    )

    raw_changed = make_raw(snapshot, adopted)
    raw_changed["days"][0]["post_group_groups"][0][
        "support_strategy"
    ] = "新支持"
    stale = inputs.build_ai_facts(adopted, raw_changed)["stale_sources"]
    assert [item["field_path"] for item in stale] == [
        "materials_provenance.basis"
    ]
    assert stale[0]["details"]["reason"] == "materials_basis_changed"

    weekly_changed = w.apply_patch(
        adopted,
        {
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "后续周稿文字",
                }
            }
        },
        snapshot,
    )
    stale = inputs.build_ai_facts(
        weekly_changed, make_raw(snapshot, weekly_changed)
    )["stale_sources"]
    assert [item["field_path"] for item in stale] == [
        "materials_provenance.basis"
    ]
    assert stale[0]["details"]["reason"] == "materials_basis_changed"


def test_materials_facts_v2_suggested_only_needs_trusted_version_and_tracks_changes():
    snapshot, content, _daily_contents = _history_fixture()
    saved = w.apply_patch(
        content,
        {
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "周稿改目标",
                }
            }
        },
        snapshot,
    )
    raw = make_raw(snapshot, saved)
    projection = inputs.project_weekly_input(
        "weekly_materials_generate", raw, saved
    )
    assert projection.server_manifest["schema_version"] == 2
    adopted = _adopt_material_facts(snapshot, saved, projection)
    items = adopted["materials_provenance"]["items"]
    assert items and all(
        item["origin"] == "suggested" and item["evidence_refs"] == []
        for item in items
    )
    adopted_raw = make_raw(snapshot, adopted)
    assert (
        inputs.build_ai_facts(
            adopted, adopted_raw, materials_input_schema_version=2
        )["stale_sources"]
        == []
    )
    # A pure call without a type stays compatible with V1.  This V2 provenance
    # has no weekly citation, so only the trusted version can identify it.
    untagged = inputs.build_ai_facts(adopted, adopted_raw)["stale_sources"]
    assert [item["field_path"] for item in untagged] == [
        "materials_provenance.basis"
    ]
    assert untagged[0]["details"]["reason"] == "materials_basis_changed"

    again = w.apply_patch(
        adopted,
        {
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "shared_objectives": "二次改目标",
                }
            }
        },
        snapshot,
    )
    stale = inputs.build_ai_facts(
        again, make_raw(snapshot, again), materials_input_schema_version=2
    )["stale_sources"]
    assert [item["field_path"] for item in stale] == [
        "materials_provenance.basis"
    ]
    assert stale[0]["details"]["reason"] == "materials_basis_changed"

    version_changed = make_raw(snapshot, adopted)
    for day in version_changed["days"]:
        if day["source"] is not None:
            day["source"]["content_version"] = 2
    stale = inputs.build_ai_facts(
        adopted, version_changed, materials_input_schema_version=2
    )["stale_sources"]
    assert [item["field_path"] for item in stale] == [
        "materials_provenance.basis"
    ]
    assert stale[0]["details"]["reason"] in (
        "materials_basis_changed",
        "materials_basis_unresolved",
    )

    deleted = make_raw(snapshot, adopted)
    for day in deleted["days"]:
        day["source"] = None
        day["source_state"] = (
            "no_plan" if day["day_state"] == "teaching" else "none_required"
        )
        day["morning_groups"] = []
        day["post_group_groups"] = []
    stale = inputs.build_ai_facts(
        adopted, deleted, materials_input_schema_version=2
    )["stale_sources"]
    assert [item["field_path"] for item in stale] == [
        "materials_provenance.basis"
    ]
    assert stale[0]["details"]["reason"] == "materials_basis_unresolved"


class WeeklyInputHistoryOrmTests(LocalTestCase):
    def setUp(self):
        super().setUp()
        self.runtime = self.make_runtime()
        self.runtime.launch_id = str(uuid.uuid4())
        self.session = self.runtime.session()
        self.addCleanup(self.session.close)
        profile_service.initialize(
            self.session,
            normalize_initialization(
                request_id=str(uuid.uuid4()),
                display_name="测试教师",
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date="2026-09-07",
                end_date="2026-10-30",
                school_name="测试幼儿园",
            ),
        )
        self.session.commit()
        self.profile = self.session.scalars(select(LocalProfile)).one()
        self.term = self.session.scalars(select(LocalTerm)).one()
        self.settings = self.session.get(LocalSettings, "singleton")
        ai_config_service.patch_config(
            self.session,
            expected_ai_config_version=0,
            base_url="https://api.example.com/v1",
            model="test-model",
            secret="test-secret",
            secret_provided=True,
            request_id=str(uuid.uuid4()),
            credential_root=self.runtime.credential_root,
        )
        self.session.commit()
        daily_plan_service.create_or_open(
            self.session,
            plan_date=date(2026, 9, 8),
            raw_lesson_plan=None,
            adopted_content={
                "morning_talk": {"topic": "秋天"},
                "group_activity": {
                    "theme": "树叶",
                    "objectives": "观察",
                    "process": "看一看",
                },
                "morning_games": [
                    {
                        "group_kind": "collective",
                        "games": [{"name": "老狼老狼几点了"}],
                        "shared_objectives": "听信号",
                        "guidance_points": "注意安全",
                        "focus_guidance": "观察反应",
                    }
                ],
                "post_group_games": [
                    {
                        "context_kind": "area",
                        "area": "积木区",
                        "games": [{"name": "搭小桥"}],
                        "objectives": "合作",
                        "guidance": "协商",
                        "support_strategy": "提供材料",
                    }
                ],
            },
        )
        self.session.commit()
        preview = weekly_plan_service.create_preview(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.runtime.launch_id,
            session_scope_hash="scope",
            term_id=self.term.id,
            week_anchor_date=date(2026, 9, 7),
        )
        result, created = weekly_plan_service.create_or_open(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.runtime.launch_id,
            session_scope_hash="scope",
            request_id=str(uuid.uuid4()),
            term_id=self.term.id,
            week_anchor_date=date(2026, 9, 7),
            expected_config_version=self.settings.config_version,
            context_token=preview["create_token"],
        )
        self.assertTrue(created)
        self.session.commit()
        self.plan_id = result["weekly_plan_id"]
        self.version = result["draft"]["version"]

    @staticmethod
    def _selector(candidate: dict) -> dict:
        return {
            key: candidate[key]
            for key in (
                "source_kind",
                "daily_plan_id",
                "content_id",
                "content_version",
                "content_hash",
                "section",
                "group_id",
                "game_id",
            )
        }

    def _create_tasks(self, *, legacy_v1: bool = False) -> list[str]:
        plan = self.session.get(LocalWeeklyPlan, self.plan_id)
        snapshot = weekly_plan_service._live_snapshot(self.session, plan)
        candidates = w.build_source_candidates(snapshot)
        morning = next(
            item for item in candidates if item["category"] == "collective"
        )
        focus = next(item for item in candidates if item["category"] == "focus")
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            patch={
                "outdoor_game_slots": {
                    "collective_1": self._selector(morning),
                },
                "focus_area": self._selector(focus),
            },
        )
        edited = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=saved["draft"]["version"],
            patch={
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "shared_objectives": "教师改目标",
                    }
                }
            },
        )
        version = edited["draft"]["version"]

        def create() -> list[str]:
            env_result, _ = weekly_ai_service.create_weekly_tasks(
                self.session,
                runtime=self.runtime,
                profile_id=self.profile.id,
                plan_id=self.plan_id,
                request_id=str(uuid.uuid4()),
                expected_draft_version=version,
                operation_kind=weekly_ai_service.COLUMNS,
                task_specs=[
                    weekly_ai_service.WeeklyTaskSpec(
                        "weekly_environment_setup", "environment_setup"
                    )
                ],
            )
            materials_result, _ = weekly_ai_service.create_weekly_tasks(
                self.session,
                runtime=self.runtime,
                profile_id=self.profile.id,
                plan_id=self.plan_id,
                request_id=str(uuid.uuid4()),
                expected_draft_version=version,
                operation_kind=weekly_ai_service.MATERIALS,
                task_specs=[
                    weekly_ai_service.WeeklyTaskSpec(
                        "weekly_materials_generate", "materials"
                    )
                ],
            )
            return [
                env_result["tasks"][0]["task_id"],
                materials_result["tasks"][0]["task_id"],
            ]

        if not legacy_v1:
            return create()
        original = inputs.project_weekly_input

        def forced_v1(*args, **kwargs):
            kwargs["input_schema_version"] = 1
            return original(*args, **kwargs)

        with mock.patch.object(
            inputs, "project_weekly_input", side_effect=forced_v1
        ):
            return create()

    def _task_input(self, task_id: str) -> tuple[LocalAITask, LocalAIInput]:
        task = self.session.get(LocalAITask, task_id, populate_existing=True)
        self.assertIsNotNone(task)
        inp = self.session.get(
            LocalAIInput, task.input_id, populate_existing=True
        )
        self.assertIsNotNone(inp)
        return task, inp

    def test_orm_validate_input_row_and_claim_accept_trusted_history(self):
        task_ids = self._create_tasks(legacy_v1=True)
        plan = self.session.get(LocalWeeklyPlan, self.plan_id, populate_existing=True)
        for task_id in task_ids:
            _task, inp = self._task_input(task_id)
            frozen = self.session.get(
                LocalWeeklyPlanContent,
                inp.weekly_draft_id,
                populate_existing=True,
            )
            self.assertEqual(
                frozen.content_json["outdoor_game_slots"]["collective_1"][
                    "shared_objectives"
                ],
                "教师改目标",
            )
            self.assertEqual(
                inp.dependencies_json["selected"]["outdoor_game_slots"][
                    "collective_1"
                ]["value"]["shared_objectives"],
                "听信号",
            )
            projected = weekly_ai_candidates.validate_input_row(
                self.session, plan=plan, input_row=inp
            )
            self.assertEqual(projected.dependency_hash, inp.dependency_hash)
            self.assertEqual(projected.payload, inp.payload_json)
        claim = ai_task_service.claim_next(
            self.runtime, now=ai_task_service._now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertEqual(claim.source_kind, "weekly_plan")
        self.assertEqual(claim.weekly_plan_id, self.plan_id)
        self.assertIn(claim.task_type, (
            "weekly_environment_setup",
            "weekly_materials_generate",
        ))

    def test_orm_validate_input_row_and_claim_reject_tampered_history_input(self):
        task_ids = self._create_tasks(legacy_v1=True)
        plan = self.session.get(LocalWeeklyPlan, self.plan_id, populate_existing=True)
        begin_immediate(self.session)
        for task_id in task_ids:
            _task, inp = self._task_input(task_id)
            deps = copy.deepcopy(inp.dependencies_json)
            deps["selected"]["outdoor_game_slots"]["collective_1"]["value"][
                "name"
            ] = "篡改游戏"
            inp.dependencies_json = deps
        self.session.commit()
        for task_id in task_ids:
            _task, inp = self._task_input(task_id)
            with self.assertRaises(LocalStorageError):
                weekly_ai_candidates.validate_input_row(
                    self.session, plan=plan, input_row=inp
                )
        with self.assertRaises(LocalStorageError):
            ai_task_service.claim_next(
                self.runtime, now=ai_task_service._now(), started_ticks=1
            )
        self.session.expire_all()
        for task_id in task_ids:
            self.assertEqual(self.session.get(LocalAITask, task_id).status, "pending")
            self.assertEqual(
                self.session.query(LocalAIExecution)
                .filter(LocalAIExecution.task_id == task_id)
                .count(),
                0,
            )

    def test_orm_auto_v2_validate_claim_candidate_and_stale(self):
        task_ids = self._create_tasks()
        plan = self.session.get(
            LocalWeeklyPlan, self.plan_id, populate_existing=True
        )
        for task_id in task_ids:
            _task, inp = self._task_input(task_id)
            self.assertEqual(inp.input_schema_version, 2)
            self.assertEqual(
                inp.dependencies_json["_server_manifest"]["schema_version"], 2
            )
            frozen = self.session.get(
                LocalWeeklyPlanContent,
                inp.weekly_draft_id,
                populate_existing=True,
            )
            self.assertEqual(
                frozen.content_json["outdoor_game_slots"]["collective_1"][
                    "shared_objectives"
                ],
                "教师改目标",
            )
            self.assertEqual(
                inp.dependencies_json["selected"]["outdoor_game_slots"][
                    "collective_1"
                ]["value"]["shared_objectives"],
                "教师改目标",
            )
            projected = weekly_ai_candidates.validate_input_row(
                self.session, plan=plan, input_row=inp
            )
            self.assertEqual(projected.dependency_hash, inp.dependency_hash)
            self.assertEqual(projected.payload, inp.payload_json)

        claim = ai_task_service.claim_next(
            self.runtime, now=ai_task_service._now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertEqual(claim.source_kind, "weekly_plan")
        self.assertEqual(claim.payload["schema_version"], 1)
        self.assertEqual(
            claim.payload["selection"]["outdoor_game_slots"]["collective_1"][
                "origin"
            ],
            "weekly_saved",
        )
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(
                self.session, claim, ai_task_service._now()
            )
        )
        candidate_value = (
            {"text": "1. 环境一\n2. 环境二\n3. 环境三"}
            if claim.task_type == "weekly_environment_setup"
            else {
                "items": [
                    {
                        "text": "合成材料",
                        "origin": "suggested",
                        "evidence_refs": [],
                    }
                ]
            }
        )
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(
                        candidate_value, ensure_ascii=False
                    ),
                },
                ai_task_service._now(),
            )
        )
        self.session.expire_all()
        candidate = self.session.scalars(
            select(LocalAICandidate).where(
                LocalAICandidate.task_id == claim.task_id
            )
        ).one()
        self.assertEqual(candidate.schema_version, 2)
        plan = self.session.get(
            LocalWeeklyPlan, self.plan_id, populate_existing=True
        )
        content = self.session.get(
            LocalWeeklyPlanContent, plan.current_draft_id, populate_existing=True
        )
        inp = self.session.get(
            LocalAIInput, claim.input_id, populate_existing=True
        )
        self.assertEqual(
            weekly_ai_candidates.eligibility(
                self.session,
                plan=plan,
                content=content,
                candidate=candidate,
                input_row=inp,
            ),
            "eligible",
        )

        weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=plan.current_draft_version,
            patch={
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "shared_objectives": "再次改目标",
                    }
                }
            },
        )
        self.session.expire_all()
        self.assertIsNone(
            ai_task_service.claim_next(
                self.runtime, now=ai_task_service._now(), started_ticks=1
            )
        )
        self.session.expire_all()
        remaining = [
            task_id for task_id in task_ids if task_id != claim.task_id
        ]
        self.assertEqual(len(remaining), 1)
        task = self.session.get(LocalAITask, remaining[0])
        self.assertEqual(task.status, "paused")
        self.assertEqual(task.reason, "source_changed")
        self.assertEqual(
            self.session.query(LocalAIExecution)
            .filter(LocalAIExecution.task_id == remaining[0])
            .count(),
            0,
        )

    def test_orm_v2_materials_checks_unselected_days_and_unexecuted_tamper(self):
        daily_plan_service.create_or_open(
            self.session,
            plan_date=date(2026, 9, 9),
            raw_lesson_plan=None,
            adopted_content={
                "morning_talk": {"topic": "第二天晨谈"},
                "group_activity": {
                    "theme": "第二天活动",
                    "objectives": "第二天目标",
                    "process": "第二天过程",
                },
                "morning_games": [
                    {
                        "group_kind": "collective",
                        "games": [{"name": "第二天游戏"}],
                        "shared_objectives": "第二天共同目标",
                        "guidance_points": "第二天指导",
                        "focus_guidance": "第二天重点",
                    }
                ],
                "post_group_games": [
                    {
                        "context_kind": "area",
                        "area": "积木区",
                        "games": [{"name": "第二天区域游戏"}],
                        "objectives": "第二天区域目标",
                        "guidance": "第二天区域指导",
                        "support_strategy": "第二天支持",
                    }
                ],
            },
        )
        self.session.commit()
        task_ids = self._create_tasks()
        plan = self.session.get(
            LocalWeeklyPlan, self.plan_id, populate_existing=True
        )
        materials_task_id = task_ids[1]
        task, inp = self._task_input(materials_task_id)
        self.assertEqual(inp.input_schema_version, 2)
        by_date = {
            item["date"]: item
            for item in inp.dependencies_json["daily_sources"]
        }
        self.assertIn("2026-09-08", by_date)
        self.assertIn("2026-09-09", by_date)
        self.assertEqual(
            by_date["2026-09-09"]["group_activity_process"], "第二天过程"
        )
        self.assertEqual(
            by_date["2026-09-09"]["morning_talk_topic"], "第二天晨谈"
        )
        projected = weekly_ai_candidates.validate_input_row(
            self.session, plan=plan, input_row=inp
        )
        self.assertEqual(projected.dependency_hash, inp.dependency_hash)

        # A row with no execution or a cancelled task is not exempt from
        # validating every daily original still bound to the input.
        begin_immediate(self.session)
        deps = copy.deepcopy(inp.dependencies_json)
        second_day = next(
            item
            for item in deps["daily_sources"]
            if item["date"] == "2026-09-09"
        )
        second_day["group_activity_process"] = "篡改过程"
        inp.dependencies_json = deps
        inp.dependency_hash = inputs.dependency_hash(deps)
        self.session.commit()
        self.assertEqual(
            self.session.query(LocalAIExecution)
            .filter(LocalAIExecution.task_id == materials_task_id)
            .count(),
            0,
        )
        with self.assertRaises(LocalStorageError):
            weekly_ai_candidates.validate_input_row(
                self.session, plan=plan, input_row=inp
            )
        begin_immediate(self.session)
        task.status = "cancelled"
        self.session.commit()
        with self.assertRaises(LocalStorageError):
            weekly_ai_candidates.validate_input_row(
                self.session, plan=plan, input_row=inp
            )

    def test_orm_v2_suggested_material_facts_fresh_then_weekly_edit_stale(self):
        plan = self.session.get(LocalWeeklyPlan, self.plan_id)
        snapshot = weekly_plan_service._live_snapshot(self.session, plan)
        candidates = w.build_source_candidates(snapshot)
        morning = next(
            item for item in candidates if item["category"] == "collective"
        )
        focus = next(
            item for item in candidates if item["category"] == "focus"
        )
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            patch={
                "outdoor_game_slots": {
                    "collective_1": self._selector(morning),
                },
                "focus_area": self._selector(focus),
            },
        )
        edited = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=saved["draft"]["version"],
            patch={
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "shared_objectives": "教师改目标",
                    }
                }
            },
        )
        version = edited["draft"]["version"]
        result, created = weekly_ai_service.create_weekly_tasks(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=version,
            operation_kind=weekly_ai_service.MATERIALS,
            task_specs=[
                weekly_ai_service.WeeklyTaskSpec(
                    "weekly_materials_generate", "materials"
                )
            ],
        )
        self.assertTrue(created)
        task_id = result["tasks"][0]["task_id"]
        _task, inp = self._task_input(task_id)
        self.assertEqual(inp.input_schema_version, 2)
        input_id = inp.id

        claim = ai_task_service.claim_next(
            self.runtime, now=ai_task_service._now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertEqual(claim.task_id, task_id)
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(
                self.session, claim, ai_task_service._now()
            )
        )
        candidate_value = {
            "items": [
                {
                    "text": "积木区：彩纸、胶水、剪刀",
                    "origin": "suggested",
                    "evidence_refs": [],
                }
            ]
        }
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(
                        candidate_value, ensure_ascii=False
                    ),
                },
                ai_task_service._now(),
            )
        )
        self.session.expire_all()
        candidate = self.session.scalars(
            select(LocalAICandidate).where(
                LocalAICandidate.task_id == task_id
            )
        ).one()
        preview = weekly_ai_adoption.preview_adoption(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            expected_draft_version=version,
            selections=[
                {"candidate_id": candidate.id, "target": "materials"}
            ],
            launch_id=self.runtime.launch_id,
            session_scope_hash="scope",
        )
        adopted = weekly_ai_adoption.adopt(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=version,
            preview_token=preview["preview_token"],
            launch_id=self.runtime.launch_id,
            session_scope_hash="scope",
        )
        self.assertEqual(adopted["draft"]["version"], version + 1)
        self.session.expire_all()
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        provenance = detail["draft"]["content"]["materials_provenance"]
        self.assertEqual(provenance["input_id"], input_id)
        self.assertTrue(provenance["items"])
        for item in provenance["items"]:
            self.assertEqual(item["origin"], "suggested")
            self.assertEqual(item["evidence_refs"], [])
        stale = [
            item
            for item in detail["facts"]["stale_sources"]
            if item["field_path"] == "materials_provenance.basis"
        ]
        self.assertEqual(stale, [])

        weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=adopted["draft"]["version"],
            patch={
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "shared_objectives": "二次改目标",
                    }
                }
            },
        )
        self.session.expire_all()
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        stale = [
            item
            for item in detail["facts"]["stale_sources"]
            if item["field_path"] == "materials_provenance.basis"
        ]
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["details"]["reason"], "materials_basis_changed")


def test_orm_v2_materials_unrefreshed_second_day_basis_and_tamper(tmp_path):
    case = WeeklyAIServiceFixture()
    case.setUp()
    try:
        _select_and_edit_daily(case)
        daily_plan_service.create_or_open(
            case.session,
            plan_date=date(2026, 9, 9),
            raw_lesson_plan=None,
            adopted_content={
                "morning_talk": {"topic": "第二天晨谈"},
                "group_activity": {
                    "theme": "第二天活动",
                    "objectives": "第二天目标",
                    "process": "第二天过程",
                },
                "morning_games": [
                    {
                        "group_kind": "collective",
                        "games": [{"name": "第二天游戏"}],
                        "shared_objectives": "第二天共同目标",
                        "guidance_points": "第二天指导",
                        "focus_guidance": "第二天重点",
                    }
                ],
                "post_group_games": [
                    {
                        "context_kind": "area",
                        "area": "积木区",
                        "games": [{"name": "第二天区域游戏"}],
                        "objectives": "第二天区域目标",
                        "guidance": "第二天区域指导",
                        "support_strategy": "第二天支持",
                    }
                ],
            },
        )
        case.session.commit()
        task, inp = _create_task(
            case,
            "weekly_materials_generate",
            "materials",
            weekly_ai_service.MATERIALS,
        )
        input_id = inp.id
        case.assertEqual(task.task_type, "weekly_materials_generate")
        case.assertEqual(inp.input_schema_version, 2)

        case.session.expire_all()
        inp = case.session.get(
            LocalAIInput, input_id, populate_existing=True
        )
        case.assertIsNotNone(inp)
        frozen = case.session.get(
            LocalWeeklyPlanContent,
            inp.weekly_draft_id,
            populate_existing=True,
        )
        case.assertIsNotNone(frozen)
        case.assertEqual(frozen.version, inp.source_revision)
        deterministic = {
            row["date"]: row for row in frozen.content_json["deterministic"]
        }
        case.assertIsNone(deterministic["2026-09-09"]["source"])
        case.assertEqual(
            deterministic["2026-09-09"]["source_state"], "no_plan"
        )
        case.assertIsNotNone(deterministic["2026-09-08"]["source"])
        by_date = {
            item["date"]: item
            for item in inp.dependencies_json["daily_sources"]
        }
        case.assertEqual(set(by_date), {"2026-09-08", "2026-09-09"})
        case.assertEqual(
            by_date["2026-09-08"]["morning_talk_topic"], "秋天"
        )
        case.assertEqual(
            by_date["2026-09-09"]["morning_talk_topic"], "第二天晨谈"
        )
        case.assertEqual(
            by_date["2026-09-09"]["group_activity_process"], "第二天过程"
        )

        case.session.expire_all()
        plan = case.session.get(
            LocalWeeklyPlan, case.plan_id, populate_existing=True
        )
        case.assertIsNotNone(plan)
        projected = weekly_ai_candidates.validate_input_row(
            case.session, plan=plan, input_row=inp
        )
        case.assertEqual(projected.dependency_hash, inp.dependency_hash)
        case.assertEqual(projected.payload, inp.payload_json)

        case.session.commit()
        base = tmp_path / "unrefreshed-second-day.db"
        _backup_copy(case.runtime.db_path, base)
        _assert_backup_valid(
            base, tmp_path / "unrefreshed-second-day-scratch"
        )

        begin_immediate(case.session)
        deps = copy.deepcopy(inp.dependencies_json)
        second_day = next(
            item
            for item in deps["daily_sources"]
            if item["date"] == "2026-09-09"
        )
        second_day["group_activity_process"] = "篡改第二天过程"
        tampered_hash = inputs.dependency_hash(deps)
        case.assertNotEqual(tampered_hash, inp.dependency_hash)
        inp.dependencies_json = deps
        inp.dependency_hash = tampered_hash
        case.session.commit()

        case.session.expire_all()
        plan = case.session.get(
            LocalWeeklyPlan, case.plan_id, populate_existing=True
        )
        inp = case.session.get(
            LocalAIInput, input_id, populate_existing=True
        )
        case.assertEqual(
            inp.dependency_hash, inputs.dependency_hash(inp.dependencies_json)
        )
        with case.assertRaises(LocalStorageError) as caught:
            weekly_ai_candidates.validate_input_row(
                case.session, plan=plan, input_row=inp
            )
        case.assertEqual(str(caught.exception), "AI 输入存储结构不一致")

        tampered = tmp_path / "tampered-second-day.db"
        _backup_copy(base, tampered)

        def mutate_second_day(dependencies):
            second = next(
                item
                for item in dependencies["daily_sources"]
                if item["date"] == "2026-09-09"
            )
            second["group_activity_process"] = "篡改第二天过程"

        _update_input_dependencies(tampered, input_id, mutate_second_day)
        _assert_backup_rejected(
            tampered,
            tmp_path / "tampered-second-day-scratch",
            "备份数据库周计划输入无法规范化",
        )
    finally:
        case.doCleanups()
