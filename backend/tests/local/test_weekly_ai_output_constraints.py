"""Fresh weekly AI output constraints (2026-12-13 teacher feedback)."""

from __future__ import annotations

import copy

import pytest

from app.local import ai_task_service
from app.local.prompt_bundles import CandidateInvalid


def _column(text: str) -> str:
    return ai_task_service._finish_weekly_column_output(
        "weekly_key_week_focus", text
    )


def _material_item(text: str, origin: str = "suggested") -> dict:
    return {
        "text": text,
        "origin": origin,
        "evidence_refs": [] if origin == "suggested" else [{
            "source_handle": "m1",
            "field_path": "shared_objectives",
            "start": 0,
            "end": len(text),
            "quote": text,
        }],
    }


def test_weekly_column_compacts_safe_whitespace_and_keeps_full_line_forty():
    text = (
        "1.  户外活动后 按步骤洗手 ，保持手部清洁。\n"
        "2. 进餐时按需盛饭 ，吃完再添。\n"
        "3. 午睡前把衣物叠放整齐。"
    )
    result = _column(text)
    assert result.startswith("1. 户外活动后按步骤洗手，保持手部清洁。")
    assert "\n2. " in result
    assert all(
        len(line) <= ai_task_service.WEEKLY_COLUMN_MAX_ITEM_CHARS
        for line in result.split("\n")
    )


def test_weekly_column_rejects_body_that_becomes_over_forty_with_the_number():
    body = "很" * ai_task_service.WEEKLY_COLUMN_MAX_ITEM_CHARS
    text = f"1. {body}\n2. 第二条完整做法。\n3. 第三条完整做法。"
    with pytest.raises(CandidateInvalid) as raised:
        _column(text)
    assert "40" in str(raised.value)
    assert body in text


def test_weekly_column_single_item_also_checked():
    over = "很" * (ai_task_service.WEEKLY_COLUMN_MAX_ITEM_CHARS + 1)
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_column_output(
            "weekly_home_cooperation", over
        )


def test_materials_join_embedded_continuation_line_into_one_area_line():
    validated = {
        "items": [
            _material_item("美工区：彩纸、\n剪刀、胶棒"),
        ]
    }
    result = ai_task_service._finish_weekly_materials_output(validated)
    assert result["items"][0]["text"] == "美工区：彩纸、剪刀、胶棒"
    assert "\n" not in result["items"][0]["text"]


def test_materials_split_suggested_multiple_different_area_lines_into_items():
    validated = {
        "items": [
            _material_item("美工区：彩纸、剪刀、胶棒\n建构区：积木、纸盒、胶带"),
        ]
    }
    result = ai_task_service._finish_weekly_materials_output(validated)
    assert [item["text"] for item in result["items"]] == [
        "美工区：彩纸、剪刀、胶棒",
        "建构区：积木、纸盒、胶带",
    ]


def test_materials_same_area_split_over_two_lines_is_rejected():
    with pytest.raises(CandidateInvalid) as raised:
        ai_task_service._finish_weekly_materials_output({
            "items": [
                _material_item("美工区：纸、笔、胶"),
                _material_item("美工区：花、水、布"),
            ]
        })
    assert "美工区" in str(raised.value)


def test_materials_loose_single_items_are_one_group_not_fake_areas():
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_materials_output({
            "items": [
                _material_item(text)
                for text in ("纸", "泥", "笔", "剪", "花", "线")
            ]
        })
    accepted = ai_task_service._finish_weekly_materials_output({
        "items": [
            _material_item(text)
            for text in ("纸", "水", "胶棒")
        ]
    })
    assert [item["text"] for item in accepted["items"]] == ["纸、水、胶棒"]


def test_materials_duplicates_are_not_counted_as_distinct_kinds():
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_materials_output({
            "items": [_material_item("纸、纸、纸")]
        })
    deduped = ai_task_service._finish_weekly_materials_output({
        "items": [_material_item("纸、纸、笔、胶")]
    })
    assert deduped["items"][0]["text"] == "纸、笔、胶"


def test_materials_single_extracted_item_is_rejected_without_rewriting_it():
    item = _material_item("画纸", "extracted")
    original = copy.deepcopy(item)
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_materials_output({"items": [copy.deepcopy(item)]})
    assert item == original


def test_materials_reject_too_many_kinds_and_over_35_chars():
    too_many = {
        "items": [
            _material_item("美工区：彩纸、剪刀、胶棒、毛线、纽扣、亮片"),
        ]
    }
    with pytest.raises(CandidateInvalid) as raised:
        ai_task_service._finish_weekly_materials_output(too_many)
    assert "5" in str(raised.value)

    over = {
        "items": [
            _material_item("美工区：" + "很" * 40),
        ]
    }
    with pytest.raises(CandidateInvalid) as raised:
        ai_task_service._finish_weekly_materials_output(over)
    assert "35" in str(raised.value)


def test_materials_never_rewrite_extracted_text_or_evidence():
    item = _material_item(
        "美工区：彩纸、剪刀、胶棒、毛线、纽扣、亮片", "extracted"
    )
    original = copy.deepcopy(item)
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_materials_output({"items": [copy.deepcopy(item)]})
    assert item == original


def test_self_choice_objective_is_required_on_fresh_games_output():
    empty = {
        "outdoor_game_slots": {
            "collective_1": None,
            "collective_2": None,
            "free_choice_1": {
                "name": "自选骑行闯关（骑行区）",
                "shared_objectives": "  ",
            },
        }
    }
    with pytest.raises(CandidateInvalid):
        ai_task_service._assert_weekly_game_objectives(empty)
    with pytest.raises(CandidateInvalid):
        ai_task_service._assert_weekly_scoped_free_choice(
            {"outdoor_game_slots": {"free_choice_1": None}},
            "free_choice_1",
        )
    one_point = {
        "outdoor_game_slots": {
            "free_choice_1": {
                "name": "自选骑行闯关（骑行区）",
                "shared_objectives": "能按自己的路线骑行并尝试绕过障碍",
            }
        }
    }
    with pytest.raises(CandidateInvalid):
        ai_task_service._assert_weekly_game_objectives(one_point)


def test_scoped_existing_free_choice_requires_the_same_name():
    value = {
        "outdoor_game_slots": {
            "free_choice_1": {
                "name": "另一款游戏",
                "shared_objectives": "1. 能自选路线\n2. 能绕过障碍\n3. 能注意安全",
            }
        }
    }
    with pytest.raises(CandidateInvalid):
        ai_task_service._assert_weekly_scoped_free_choice(
            value, "free_choice_1", "自选骑行闯关（骑行区）"
        )
    value["outdoor_game_slots"]["free_choice_1"]["name"] = "自选骑行闯关（骑行区）"
    ai_task_service._assert_weekly_scoped_free_choice(
        value, "free_choice_1", "自选骑行闯关（骑行区）"
    )


def test_objective_point_counting_matches_frontend_examples():
    from app.local import weekly_plan_content

    examples = (
        "一、观察。二、尝试。三、轮流。",
        "①观察②尝试③轮流",
        "1. 观察\n2. 尝试\n3. 轮流",
        "观察；尝试；轮流",
    )
    for text in examples:
        assert (
            len(weekly_plan_content.parse_free_choice_objective_points(text))
            == 3
        ), text
    assert (
        len(
            weekly_plan_content.parse_free_choice_objective_points(
                "能自己选择路线并绕过障碍"
            )
        )
        == 1
    )


def test_home_cooperation_selects_one_complete_short_task_from_many_paragraphs():
    text = (
        "家园共育：请家长和孩子一起收集秋天的树叶，带到幼儿园分享。\n"
        "家长朋友们，请每天陪孩子练习正确洗手。\n"
        "请和孩子一起整理小书包，认识自己的物品。\n"
        "周末可以陪孩子观察小区里的树木变化。"
    )
    result = ai_task_service._finish_weekly_column_output(
        "weekly_home_cooperation", text
    )
    assert result == "请家长和孩子一起收集秋天的树叶，带到幼儿园分享。"
    assert len(result) <= 40
    assert "家园共育" not in result
    assert "家长朋友们" not in result


def test_home_cooperation_keeps_one_sentence_from_a_long_paragraph():
    text = (
        "家园共育：请家长和孩子一起收集秋天的树叶，带到幼儿园分享。"
        "家长朋友们，请每天陪孩子练习正确洗手。"
        "请和孩子一起整理小书包，认识自己的物品。"
    )
    result = ai_task_service._finish_weekly_column_output(
        "weekly_home_cooperation", text
    )
    assert result == "请家长和孩子一起收集秋天的树叶，带到幼儿园分享。"


def test_home_cooperation_rejects_a_single_overlong_sentence_without_cutting():
    text = "请家长每天陪孩子一起观察小区里的树木变化并收集不同形状的树叶带到幼儿园和同伴分享。"
    assert len(text) > 40
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_column_output(
            "weekly_home_cooperation", text
        )


def test_existing_free_choice_one_or_two_points_preserved_and_three_not_overwritten():
    value = {
        "outdoor_game_slots": {
            "free_choice_1": {
                "name": "自选骑行闯关（骑行区）",
                "shared_objectives": "1. 能沿路线骑行\n2. 能绕过障碍\n3. 能轮流游戏",
            }
        }
    }
    ai_task_service._assert_weekly_scoped_free_choice(
        value, "free_choice_1", "自选骑行闯关（骑行区）"
    )
    assert (
        value["outdoor_game_slots"]["free_choice_1"]["shared_objectives"]
        == "1. 能沿路线骑行\n2. 能绕过障碍\n3. 能轮流游戏"
    )

    # Existing 1/2 points stay verbatim and are supplemented to exactly three.
    candidate = {
        "outdoor_game_slots": {
            "free_choice_1": {
                "name": "自选骑行闯关（骑行区）",
                "shared_objectives": "①观察②尝试③轮流",
            }
        }
    }
    ai_task_service._assert_weekly_scoped_free_choice(
        candidate,
        "free_choice_1",
        "自选骑行闯关（骑行区）",
        "一、观察。二、尝试。",
    )
    assert (
        candidate["outdoor_game_slots"]["free_choice_1"]["shared_objectives"]
        == "一、观察。二、尝试。\n3. 轮流"
    )

    # A complete three-point objective is not overwritten by a later candidate.
    three = {
        "outdoor_game_slots": {
            "free_choice_1": {
                "name": "自选骑行闯关（骑行区）",
                "shared_objectives": "1. 新一\n2. 新二\n3. 新三",
            }
        }
    }
    ai_task_service._assert_weekly_scoped_free_choice(
        three,
        "free_choice_1",
        "自选骑行闯关（骑行区）",
        "①观察②尝试③轮流",
    )
    assert (
        three["outdoor_game_slots"]["free_choice_1"]["shared_objectives"]
        == "①观察②尝试③轮流"
    )

    # A fresh scoped candidate without an existing objective must provide three
    # distinct short points and is formatted as numbered real lines.
    fresh = {
        "outdoor_game_slots": {
            "free_choice_1": {
                "name": "自选骑行闯关（骑行区）",
                "shared_objectives": "能沿路线骑行；能绕过障碍；能轮流游戏",
            }
        }
    }
    ai_task_service._assert_weekly_scoped_free_choice(
        fresh, "free_choice_1", "自选骑行闯关（骑行区）"
    )
    assert (
        fresh["outdoor_game_slots"]["free_choice_1"]["shared_objectives"]
        == "1. 能沿路线骑行\n2. 能绕过障碍\n3. 能轮流游戏"
    )
    with pytest.raises(CandidateInvalid):
        ai_task_service._assert_weekly_scoped_free_choice(
            {
                "outdoor_game_slots": {
                    "free_choice_1": {
                        "name": "自选骑行闯关（骑行区）",
                        "shared_objectives": "1. 能沿路线骑行\n2. 能绕过障碍",
                    }
                }
            },
            "free_choice_1",
            "自选骑行闯关（骑行区）",
        )


def test_home_cooperation_accepts_one_complete_short_sentence():
    text = "请家长和孩子一起收集树叶并带到幼儿园分享。"
    assert len(text) <= ai_task_service.HOME_COOPERATION_MAX_CHARS == 28
    assert ai_task_service._finish_weekly_column_output(
        "weekly_home_cooperation", text
    ) == text
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_column_output(
            "weekly_home_cooperation",
            "请家长和孩子一起用废旧纸盒制作一个小汽车，并带到幼儿园分享。",
        )


def test_home_cooperation_strips_prefix_and_keeps_one_sentence_under_twenty_eight():
    text = "家园共育：请家长和孩子一起收集树叶并带到幼儿园分享。家长朋友们，请每天陪孩子洗手。"
    result = ai_task_service._finish_weekly_column_output(
        "weekly_home_cooperation", text
    )
    assert result == "请家长和孩子一起收集树叶并带到幼儿园分享。"
    assert "家园共育" not in result
    assert len(result) <= 28


def test_materials_mixed_single_area_and_unlabeled_line_normalizes_or_rejects():
    accepted = ai_task_service._finish_weekly_materials_output(
        {
            "items": [
                _material_item("美工区：彩纸、剪刀、胶棒"),
                _material_item("胶棒、毛线、纽扣"),
            ]
        }
    )
    assert [item["text"] for item in accepted["items"]] == [
        "美工区：彩纸、剪刀、胶棒、毛线、纽扣"
    ]
    with pytest.raises(CandidateInvalid):
        ai_task_service._finish_weekly_materials_output(
            {
                "items": [
                    _material_item("美工区：彩纸、剪刀、胶棒"),
                    _material_item("胶棒、毛线、纽扣、亮片、橡皮泥、树枝"),
                ]
            }
        )
