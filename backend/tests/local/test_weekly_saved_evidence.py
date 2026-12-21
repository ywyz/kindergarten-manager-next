"""Pure weekly saved-evidence contract tests for manifest v2 and w/q handles."""

from __future__ import annotations

import copy
import json

import pytest

from app.local import weekly_ai_contracts as c
from app.local import weekly_ai_inputs as inputs
from app.local import weekly_materials as m
from app.local import weekly_plan_content as w
from tests.local.weekly_ai_fake_transport import (
    make_raw,
    make_snapshot,
    selected_content,
)

WEEKLY_NAME = "周稿改名"
WEEKLY_AREA = "周稿区域"
WEEKLY_FOCUS_NAME = "周稿重点游戏"


def _fixture():
    snapshot = make_snapshot()
    _, content = selected_content(snapshot)
    content = w.apply_patch(
        content,
        {
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "name": WEEKLY_NAME,
                    "shared_objectives": "周稿目标",
                    "guidance_points": "周稿指导",
                    "focus_guidance": "周稿重点",
                }
            },
            "focus_area": {
                "source_kind": "teacher_override",
                "area": WEEKLY_AREA,
                "name": WEEKLY_FOCUS_NAME,
                "objectives": "周稿区域目标",
                "guidance": "周稿区域指导",
                "support_strategy": "周稿支持",
            },
        },
        snapshot,
    )
    slot = content["outdoor_game_slots"]["collective_1"]
    focus = content["focus_area"]

    def origin(value):
        day = next(
            day
            for day in snapshot["days"]
            if day["source"]
            and day["source"]["daily_plan_id"] == value["daily_plan_id"]
        )
        groups = (
            day["morning_groups"]
            if value["section"] == "morning_games"
            else day["post_group_groups"]
        )
        group = next(g for g in groups if g["group_id"] == value["group_id"])
        game = next(g for g in group["games"] if g["game_id"] == value["game_id"])
        return day, group, game

    day, group, game = origin(slot)
    source = day["source"]
    weekly_morning = {
        "kind": "weekly_morning_game",
        "date": day["date"],
        "daily_plan_id": source["daily_plan_id"],
        "content_id": source["content_id"],
        "content_version": source["content_version"],
        "content_hash": source["content_hash"],
        "group_id": group["group_id"],
        "group_kind": group["group_kind"],
        "game_id": game["game_id"],
        "name": slot["name"],
        "shared_objectives": slot["shared_objectives"],
        "guidance_points": slot["guidance_points"],
        "focus_guidance": slot["focus_guidance"],
    }
    old_morning = {
        "kind": "morning_game",
        "date": day["date"],
        "daily_plan_id": source["daily_plan_id"],
        "content_id": source["content_id"],
        "content_version": source["content_version"],
        "content_hash": source["content_hash"],
        "group_id": group["group_id"],
        "group_kind": group["group_kind"],
        "game_id": game["game_id"],
        "name": game["name"],
        "shared_objectives": group["shared_objectives"],
        "guidance_points": group["guidance_points"],
        "focus_guidance": group["focus_guidance"],
    }
    focus_day, focus_group, focus_game = origin(focus)
    focus_source = focus_day["source"]
    weekly_post = {
        "kind": "weekly_post_group_game",
        "date": focus_day["date"],
        "daily_plan_id": focus_source["daily_plan_id"],
        "content_id": focus_source["content_id"],
        "content_version": focus_source["content_version"],
        "content_hash": focus_source["content_hash"],
        "group_id": focus_group["group_id"],
        "context_kind": focus_group["context_kind"],
        "area": focus["area"],
        "game_id": focus_game["game_id"],
        "name": focus["name"],
        "objectives": focus["objectives"],
        "guidance": focus["guidance"],
        "support_strategy": focus["support_strategy"],
    }
    handles = {"m1": old_morning, "w1": weekly_morning, "q1": weekly_post}
    return snapshot, content, handles


def _manifest(
    handles: dict | None = None,
    *,
    schema_version: object = 2,
    task_type: str = "weekly_materials_generate",
) -> dict:
    if handles is None:
        handles = _fixture()[2]
    return {
        "schema_version": schema_version,
        "task_type": task_type,
        "plan": {
            "weekly_plan_id": "plan-1",
            "draft_id": "draft-1",
            "draft_version": 2,
            "content_hash": "a" * 64,
            "profile_id": "profile-1",
            "class_id": "class-1",
            "term_id": "term-1",
            "week_anchor_date": "2026-09-07",
            "week_number": 2,
        },
        "source_context_hash": "b" * 64,
        "handles": copy.deepcopy(handles),
    }


def _wire(name: str = WEEKLY_NAME, area: str = WEEKLY_AREA) -> list[dict]:
    return [
        {
            "text": "彩纸",
            "origin": "extracted",
            "evidence_refs": [
                {
                    "source_handle": "w1",
                    "field_path": "name",
                    "start": 0,
                    "end": len(name),
                    "quote": name,
                },
                {
                    "source_handle": "q1",
                    "field_path": "area",
                    "start": 0,
                    "end": len(area),
                    "quote": area,
                },
            ],
        }
    ]


def _materials_basis(snapshot: dict, content: dict) -> dict:
    raw = make_raw(snapshot, content)
    projected = inputs.project_weekly_input(
        "weekly_materials_generate", raw, content
    )
    deps = inputs.build_business_dependency_view(projected.dependencies)
    return {key: deps.get(key) for key in w.BASIS_KEYS}


def _adopt(
    snapshot: dict,
    content: dict,
    manifest: dict,
    *,
    wire: list[dict] | None = None,
) -> dict:
    basis = _materials_basis(snapshot, content)
    return w.apply_weekly_ai_adoption(
        content,
        target="materials",
        candidate_value={"items": _wire() if wire is None else wire},
        adoption={
            "candidate_id": "candidate-1",
            "candidate_hash": "c" * 64,
            "input_id": "input-1",
            "execution_id": "execution-1",
            "contract_version": 1,
            "dependency_hash": "d" * 64,
            "adopter_profile_id": "profile-1",
            "adopted_draft_id": "draft-2",
            "adopted_draft_version": 2,
            "adopted_at": "2026-11-03T00:00:00+00:00",
        },
        basis=basis,
        server_manifest=manifest,
    )


def test_manifest_v2_normalizes_weekly_handles_and_rejects_v1_or_other_tasks():
    handles = _fixture()[2]
    validated = c.validate_handle_manifest(_manifest(handles))
    assert validated["schema_version"] == 2
    assert list(validated["handles"]) == ["m1", "q1", "w1"]
    assert validated["handles"]["w1"]["kind"] == "weekly_morning_game"
    assert validated["handles"]["q1"]["kind"] == "weekly_post_group_game"
    assert validated["handles"]["w1"]["name"] == WEEKLY_NAME
    assert validated["handles"]["m1"]["kind"] == "morning_game"
    assert c.validate_handle_manifest(
        _manifest({"m1": handles["m1"]}, schema_version=1)
    )["schema_version"] == 1
    assert c.validate_typed_handle("w1", handles["w1"])["date"] == "2026-09-07"
    assert c.validate_typed_handle("q1", handles["q1"])["kind"] == (
        "weekly_post_group_game"
    )

    for version in (True, False, 0, 3, "2", None):
        with pytest.raises(c.WeeklyAIContractError):
            c.validate_handle_manifest(_manifest(handles, schema_version=version))
    for task_type in (
        "weekly_games_select",
        "weekly_key_week_focus",
        "weekly_habit_culture",
        "weekly_home_cooperation",
    ):
        with pytest.raises(c.WeeklyAIContractError):
            c.validate_handle_manifest(
                _manifest(handles, schema_version=2, task_type=task_type)
            )
    for task_type in (
        "weekly_environment_setup",
        "weekly_materials_generate",
    ):
        assert c.validate_handle_manifest(
            _manifest(handles, schema_version=2, task_type=task_type)
        )["task_type"] == task_type

    # v2 needs at least one new-kind handle; v1 forbids any new-kind handle.
    with pytest.raises(c.WeeklyAIContractError):
        c.validate_handle_manifest(
            _manifest({"m1": handles["m1"]}, schema_version=2)
        )
    with pytest.raises(c.WeeklyAIContractError):
        c.validate_handle_manifest(
            _manifest({"m1": handles["m1"], "w1": handles["w1"]}, schema_version=1)
        )
    with pytest.raises(c.WeeklyAIContractError):
        c.validate_handle_manifest(
            _manifest({"q1": handles["q1"]}, schema_version=1)
        )


def test_weekly_typed_handles_enforce_shape_prefix_kind_date_and_identity():
    handles = _fixture()[2]
    morning = handles["w1"]
    post = handles["q1"]
    for handle, mutate in (
        ("w1", lambda value: value.update({"group_kind": "other"})),
        ("w1", lambda value: value.update({"date": "2026/09/07"})),
        ("w1", lambda value: value.update({"date": None})),
        ("w1", lambda value: value.update({"date": True})),
        ("w1", lambda value: value.update({"name": ""})),
        ("w1", lambda value: value.update({"name": "   "})),
        ("w1", lambda value: value.update({"content_version": True})),
        ("w1", lambda value: value.update({"content_version": 0})),
        ("w1", lambda value: value.update({"content_version": None})),
        ("w1", lambda value: value.update({"content_hash": "A" * 64})),
        ("w1", lambda value: value.update({"content_hash": None})),
        ("w1", lambda value: value.update({"daily_plan_id": None})),
        ("w1", lambda value: value.update({"content_id": ""})),
        ("w1", lambda value: value.update({"group_id": None})),
        ("w1", lambda value: value.update({"game_id": None})),
        ("w1", lambda value: value.update({"extra": "x"})),
        ("w1", lambda value: value.pop("focus_guidance")),
        ("q1", lambda value: value.update({"context_kind": "other"})),
        ("q1", lambda value: value.update({"date": None})),
        ("q1", lambda value: value.update({"content_hash": "z" * 64})),
        ("q1", lambda value: value.update({"game_id": None})),
        ("q1", lambda value: value.update({"extra": "x"})),
    ):
        broken = copy.deepcopy(morning if handle == "w1" else post)
        mutate(broken)
        with pytest.raises(c.WeeklyAIContractError):
            c.validate_typed_handle(handle, broken)
        with pytest.raises(c.WeeklyAIContractError):
            c.validate_handle_manifest(_manifest({handle: broken}))

    for handle, value in (
        ("m1", morning),
        ("p1", morning),
        ("w1", {**morning, "kind": "morning_game"}),
        ("q1", {**post, "kind": "weekly_morning_game"}),
        ("w1", {**post, "kind": "weekly_post_group_game"}),
        ("w1", {**morning, "kind": "weekly_post_group_game"}),
    ):
        with pytest.raises(c.WeeklyAIContractError):
            c.validate_typed_handle(handle, value)
    with pytest.raises(c.WeeklyAIContractError):
        c.validate_typed_handle("w1", {**morning, "kind": "weekly_post_group_game"})
    with pytest.raises(c.WeeklyAIContractError):
        c.validate_typed_handle("q1", {**post, "kind": "weekly_morning_game"})


def test_materials_candidate_and_stored_candidate_accept_new_handles_strictly():
    manifest = _manifest()
    raw = json.dumps({"items": _wire()}, ensure_ascii=False)
    parsed = c.parse_materials_candidate(raw, server_manifest=manifest)
    assert parsed["items"][0]["evidence_refs"][0]["source_handle"] == "w1"
    assert parsed["items"][0]["evidence_refs"][1]["source_handle"] == "q1"
    stored = c.validate_stored_candidate(
        "weekly_materials_generate", parsed, server_manifest=manifest
    )
    assert stored == parsed and stored is not parsed
    assert c.validate_stored_candidate(
        "weekly_environment_setup",
        {"text": "环境正文"},
        server_manifest=_manifest(task_type="weekly_environment_setup"),
    ) == {"text": "环境正文"}

    def broken_ref(mutate):
        value = copy.deepcopy(parsed)
        mutate(value["items"][0]["evidence_refs"][0])
        return value

    for mutate in (
        lambda ref: ref.update({"quote": "伪造引文"}),
        lambda ref: ref.update({"start": 1, "end": len(WEEKLY_NAME) + 1}),
        lambda ref: ref.update({"field_path": "objectives"}),
        lambda ref: ref.update({"source_handle": "missing"}),
        lambda ref: ref.update({"source_handle": "q1"}),
        lambda ref: ref.update({"extra": "x"}),
    ):
        broken = broken_ref(mutate)
        with pytest.raises(c.WeeklyAIContractError):
            c.parse_materials_candidate(
                json.dumps(broken, ensure_ascii=False), server_manifest=manifest
            )
        with pytest.raises(c.WeeklyAIContractError):
            c.validate_stored_candidate(
                "weekly_materials_generate", broken, server_manifest=manifest
            )
    # Disallowed field whitelists on each new kind.
    for handle, field_path in (
        ("w1", "objectives"),
        ("q1", "context_kind"),
        ("q1", "shared_objectives"),
    ):
        value = copy.deepcopy(parsed)
        value["items"][0]["evidence_refs"] = [
            {
                "source_handle": handle,
                "field_path": field_path,
                "start": 0,
                "end": 1,
                "quote": "x",
            }
        ]
        with pytest.raises(c.WeeklyAIContractError):
            c.parse_materials_candidate(
                json.dumps(value, ensure_ascii=False), server_manifest=manifest
            )
    # New handles are never games-selection sources or valid for other tasks.
    games_value = {
        "outdoor_game_slots": {
            "collective_1": {"kind": "source", "source_handle": "w1"},
            "collective_2": None,
            "free_choice_1": None,
        },
        "focus_area": None,
    }
    with pytest.raises(c.WeeklyAIContractError):
        c.validate_stored_candidate(
            "weekly_games_select", games_value, server_manifest=manifest
        )
    with pytest.raises(c.WeeklyAIContractError):
        c.parse_materials_candidate(
            raw,
            server_manifest=_manifest(task_type="weekly_environment_setup"),
        )


def _extracted_wire(handle: str, field_path: str, quote: str) -> list[dict]:
    return [
        {
            "text": "彩纸",
            "origin": "extracted",
            "evidence_refs": [
                {
                    "source_handle": handle,
                    "field_path": field_path,
                    "start": 0,
                    "end": len(quote),
                    "quote": quote,
                }
            ],
        }
    ]


def _material_candidate(manifest: dict, wire: list[dict]) -> dict:
    return c.parse_materials_candidate(
        json.dumps({"items": wire}, ensure_ascii=False),
        server_manifest=manifest,
    )


def test_v2_stored_materials_require_focus_for_extracted_items():
    handles = _fixture()[2]
    w1 = handles["w1"]

    # A V2 materials manifest containing only selected morning games has no
    # legal focus area.  Suggested items stay valid, extraction is rejected.
    no_focus = _manifest({"w1": w1})
    suggested = _material_candidate(
        no_focus,
        [{"text": "彩纸", "origin": "suggested", "evidence_refs": []}],
    )
    assert c.validate_stored_candidate(
        "weekly_materials_generate", suggested, server_manifest=no_focus
    ) == suggested

    extracted = _material_candidate(
        no_focus, _extracted_wire("w1", "name", WEEKLY_NAME)
    )
    with pytest.raises(c.WeeklyAIContractError) as exc_info:
        c.validate_stored_candidate(
            "weekly_materials_generate", extracted, server_manifest=no_focus
        )
    assert exc_info.value.code == "WEEKLY_AI_OUTPUT_INVALID"

    # Legal saved-focus, old daily-focus and AI-focus handles permit extraction.
    q_manifest = _manifest({"w1": w1, "q1": handles["q1"]})
    q_value = _material_candidate(
        q_manifest, _extracted_wire("q1", "name", WEEKLY_FOCUS_NAME)
    )
    assert c.validate_stored_candidate(
        "weekly_materials_generate", q_value, server_manifest=q_manifest
    ) == q_value

    p1 = {**copy.deepcopy(handles["q1"]), "kind": "post_group_game"}
    p_manifest = _manifest({"w1": w1, "p1": p1})
    p_value = _material_candidate(
        p_manifest, _extracted_wire("p1", "name", WEEKLY_FOCUS_NAME)
    )
    assert c.validate_stored_candidate(
        "weekly_materials_generate", p_value, server_manifest=p_manifest
    ) == p_value

    ai_focus = {
        "kind": "ai_focus",
        "ai_item_id": "ai-1",
        "candidate_id": "candidate-ai",
        "input_id": "input-ai",
        "context_kind": "area",
        "area": "建构区",
        "name": "AI重点游戏",
        "objectives": "合作",
        "guidance": "观察",
        "support_strategy": "提供材料",
    }
    ai_manifest = _manifest({"w1": w1, "f1": ai_focus})
    ai_value = _material_candidate(
        ai_manifest, _extracted_wire("f1", "name", "AI重点游戏")
    )
    assert c.validate_stored_candidate(
        "weekly_materials_generate", ai_value, server_manifest=ai_manifest
    ) == ai_value

    # Historical V1 candidates are unchanged even without a focus handle.
    v1_manifest = _manifest({"m1": handles["m1"]}, schema_version=1)
    v1_value = _material_candidate(
        v1_manifest, _extracted_wire("m1", "name", handles["m1"]["name"])
    )
    assert c.validate_stored_candidate(
        "weekly_materials_generate", v1_value, server_manifest=v1_manifest
    ) == v1_value


def test_matches_selected_source_links_weekly_handles_to_saved_selection():
    _snapshot, content, handles = _fixture()
    basis = m.build_materials_basis(grade="small", content=content)
    morning_value = basis["selected"]["outdoor_game_slots"]["collective_1"]["value"]
    focus_value = basis["selected"]["focus_area"]["value"]
    morning = handles["w1"]
    post = handles["q1"]
    assert w._matches_selected_source(morning, morning_value, "collective_1")
    assert w._matches_selected_source(post, focus_value, None)

    assert not w._matches_selected_source(morning, morning_value, "free_choice_1")
    assert not w._matches_selected_source(morning, focus_value, None)
    assert not w._matches_selected_source(post, focus_value, "collective_1")
    for field, bad in (
        ("group_kind", "free_choice"),
        ("game_id", "other-game"),
        ("group_id", "other-group"),
        ("daily_plan_id", "other-plan"),
        ("content_id", "other-content"),
        ("content_version", 2),
        ("content_hash", "f" * 64),
        ("name", "错原文"),
        ("shared_objectives", "错目标"),
        ("guidance_points", "错指导"),
        ("focus_guidance", "错重点"),
    ):
        broken = {**morning, field: bad}
        assert not w._matches_selected_source(broken, morning_value, "collective_1")
    for field, bad in (
        ("context_kind", "outdoor"),
        ("area", "错区域"),
        ("game_id", "other-game"),
        ("daily_plan_id", "other-plan"),
        ("content_id", "other-content"),
        ("content_version", 2),
        ("content_hash", "f" * 64),
        ("name", "错重点原文"),
        ("objectives", "错目标"),
        ("guidance", "错指导"),
        ("support_strategy", "错支持"),
    ):
        broken = {**post, field: bad}
        assert not w._matches_selected_source(broken, focus_value, None)
    for field, bad in (
        ("source_kind", "manual"),
        ("section", "post_group_games"),
    ):
        broken = {**morning_value, field: bad}
        assert not w._matches_selected_source(morning, broken, "collective_1")
    assert not w._matches_selected_source(
        post, {**focus_value, "source_kind": "ai_supplement"}, None
    )
    assert not w._matches_selected_source(
        post, {**focus_value, "section": "morning_games"}, None
    )
    # V1 old handles remain independent of the new week-saved day record.
    assert w._matches_weekly_saved_source_day(
        {"kind": "morning_game", "daily_plan_id": "plan-1", "date": "2026-09-07"},
        {"daily_sources": []},
    )
    assert w._matches_weekly_saved_source_day(
        {"kind": "post_group_game", "daily_plan_id": "plan-1", "date": "2026-09-07"},
        {"daily_sources": []},
    )


def test_materials_adoption_provenance_with_weekly_handles_and_tamper_rejections():
    snapshot, content, _handles = _fixture()
    manifest = _manifest()
    adopted = _adopt(snapshot, content, manifest)
    basis = adopted["materials_provenance"]["basis"]
    assert {
        row["date"]
        for row in basis["daily_sources"]
        if row["daily_plan_id"] == "plan-1"
    } == {"2026-09-07"}
    refs = adopted["materials_provenance"]["items"][0]["evidence_refs"]
    assert [ref["source"]["kind"] for ref in refs] == [
        "weekly_morning_game",
        "weekly_post_group_game",
    ]
    assert [
        ref["source"][field]
        for ref, field in zip(refs, ("name", "area"))
    ] == [WEEKLY_NAME, WEEKLY_AREA]
    assert [ref["source"]["date"] for ref in refs] == ["2026-09-07", "2026-09-07"]
    validated = m.validate_materials_provenance(
        adopted["materials_provenance"],
        materials=adopted["materials"],
        content=adopted,
    )
    assert validated == adopted["materials_provenance"]

    # Tampering only each weekly source.date to another valid ISO date is
    # rejected against the frozen basis's day identity.
    for index in (0, 1):
        bad_date = copy.deepcopy(adopted)
        bad_date["materials_provenance"]["items"][0]["evidence_refs"][index][
            "source"
        ]["date"] = "2026-09-08"
        with pytest.raises(w.WeeklyContentError):
            w.validate_content(bad_date)

    # An older/newer content version of the same daily plan stays the same day.
    other_version = copy.deepcopy(adopted)
    provenance = other_version["materials_provenance"]
    row = next(
        row
        for row in provenance["basis"]["daily_sources"]
        if row["daily_plan_id"] == "plan-1"
    )
    row["content_id"] = "content-older-version"
    row["content_version"] = 2
    row["content_hash"] = "f" * 64
    provenance["basis_hash"] = w.content_hash(provenance["basis"])
    validated = w.validate_content(other_version)
    assert validated["materials_provenance"]["items"][0]["evidence_refs"][0][
        "source"
    ]["date"] == "2026-09-07"

    # A new weekly source without its original day record is rejected.
    missing_day = copy.deepcopy(adopted)
    provenance = missing_day["materials_provenance"]
    provenance["basis"]["daily_sources"] = [
        row
        for row in provenance["basis"]["daily_sources"]
        if row["daily_plan_id"] != "plan-1"
    ]
    provenance["basis_hash"] = w.content_hash(provenance["basis"])
    with pytest.raises(w.WeeklyContentError):
        w.validate_content(missing_day)

    # Conflicting dates for the same real daily_plan_id are rejected.
    conflict_day = copy.deepcopy(adopted)
    provenance = conflict_day["materials_provenance"]
    row = next(
        row
        for row in provenance["basis"]["daily_sources"]
        if row["daily_plan_id"] == "plan-1"
    )
    duplicate = copy.deepcopy(row)
    duplicate["date"] = "2026-09-09"
    provenance["basis"]["daily_sources"].append(duplicate)
    provenance["basis"]["daily_sources"].sort(key=lambda item: item["date"])
    provenance["basis_hash"] = w.content_hash(provenance["basis"])
    with pytest.raises(w.WeeklyContentError):
        w.validate_content(conflict_day)

    # Wrong quote/offset is rejected even inside stored provenance.
    bad_quote = copy.deepcopy(adopted)
    bad_quote["materials_provenance"]["items"][0]["evidence_refs"][0]["quote"] = "伪造"
    with pytest.raises(w.WeeklyContentError):
        w.validate_content(bad_quote)

    # Wrong saved source text cannot borrow the edited weekly slot.
    bad_text = copy.deepcopy(adopted)
    bad_text["materials_provenance"]["items"][0]["evidence_refs"][0]["source"][
        "name"
    ] = "错原文"
    with pytest.raises(w.WeeklyContentError):
        w.validate_content(bad_text)

    # Recomputing basis_hash cannot authorize a mismatched source/selection.
    bad_basis = copy.deepcopy(adopted)
    provenance = bad_basis["materials_provenance"]
    provenance["basis"]["selected"]["outdoor_game_slots"]["collective_1"]["value"][
        "name"
    ] = "伪造依据名"
    provenance["basis_hash"] = w.content_hash(provenance["basis"])
    with pytest.raises(w.WeeklyContentError):
        w.validate_content(bad_basis)

    bad_target = copy.deepcopy(adopted)
    provenance = bad_target["materials_provenance"]
    provenance["basis"]["selected"]["outdoor_game_slots"]["collective_1"]["value"][
        "source_kind"
    ] = "manual"
    provenance["basis_hash"] = w.content_hash(provenance["basis"])
    with pytest.raises(w.WeeklyContentError):
        w.validate_content(bad_target)
