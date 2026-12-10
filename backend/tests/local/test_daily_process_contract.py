"""#23 daily process contract and Word redline tests (pure, no database)."""

from __future__ import annotations

import unittest

from app.daily_process_contract import (
    ADAPT_PATCH_SCHEMA,
    DailyProcessContractError,
    expand_adapt_patch,
    expand_adapt_stage_patch,
    extract_labeled_split_fields,
    merge_split_source_fields,
    parse_explicit_adapt_instruction,
    process_stages,
    raw_has_explicit_key_difficult,
    validate_adapt_patch_result,
    validate_inferred_points,
    validate_adapt_change,
    validate_split_adaptation_result,
    validate_split_cleanup,
    validate_split_process_boundary,
)
from app.services.word_export_mapping import diff_process

BASE = "1. 导入\n师：说说颜色。\n2. 探索\n师：比较两片叶子。\n3. 回顾\n师：分享发现。"
SAVED = BASE
TWO = "1. 导入\n师：指一指红色。\n2. 探索\n师：拿着同色叶子。\n3. 回顾\n师：分享发现。"


def changed(index: int, text: str, process: str = BASE) -> str:
    steps = process.split("\n")
    lines = process.split("\n")
    starts = [i for i, line in enumerate(lines) if line[:1].isdigit()]
    start = starts[index]
    end = starts[index + 1] if index + 1 < len(starts) else len(lines)
    lines[start:end] = text.split("\n")
    return "\n".join(lines)


class SplitCleanupTests(unittest.TestCase):
    def test_numbered_fields_on_heading_line_are_verbatim_extractions(self):
        fields = [
            "1. 探索并记录实验现象，愿意与同伴交流自己的发现。\n2. 尝试比较两种不同的材料。",
            "1. 经验准备：幼儿认识纸杯，尝试过搭建活动。\n2. 物质准备：3张卡纸和50cm绳子。",
            "1. 比较材料。",
            "1. 记录发现。",
            "一、导入\n师：看看材料并说一说。\n二、探索\n师：拿3张卡纸，比较两种搭法。",
        ]
        headings = ("活动目标", "活动准备", "活动重点", "活动难点", "活动过程")
        for colon in ("：", ":"):
            for newline in ("\n", "\r\n"):
                raw = newline.join(
                    title + colon + field.replace("\n", newline)
                    for title, field in zip(headings, fields)
                )
                with self.subTest(colon=colon, newline=newline):
                    validate_split_cleanup(raw, fields)
                    for changed in (
                        fields[1].replace("3张", "4张"),
                        fields[1].replace("50cm", "50米"),
                        fields[0].replace("两种", "三种"),
                        "\n".join(reversed(fields[0].splitlines())),
                    ):
                        with self.assertRaises(DailyProcessContractError):
                            validate_split_cleanup(raw, [changed])

    def test_colons_inside_body_do_not_create_structural_numbering(self):
        raw = "活动过程：师：1.5米长的绳子用于比较。\n记录：3.观察幼儿动作，教师逐一记录发现。"
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, ["师：2.5米长的绳子用于比较。"])
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, ["记录：4.观察幼儿动作，教师逐一记录发现。"])

    def test_equivalent_line_numbering_is_allowed_but_body_numbers_are_not(self):
        raw = (
            "一、开始部分\n1. 导入\n师：拿3张卡纸。\n"
            "二、基本部分\n（1）探索\n师：比较两片叶子。\n"
            "三、放松活动\n师：分享发现。"
        )
        validate_split_cleanup(
            raw,
            [
                "1. 开始部分\n1. 导入\n师：拿3张卡纸。\n"
                "2. 基本部分\n(1) 探索\n师：比较两片叶子。\n"
                "3. 放松活动\n师：分享发现。"
            ],
        )
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                raw,
                ["1. 开始部分\n1. 导入\n师：拿4张卡纸。\n2. 基本部分\n(1) 探索\n师：比较两片叶子。"],
            )
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                raw,
                ["1. 开始部分\n1. 导入\n师：拿三张卡纸。\n2. 基本部分\n(1) 探索\n师：比较两片叶子。"],
            )

    def test_step_deletion_reorder_and_unit_change_are_rejected(self):
        raw = "1. 导入\n师：拿50cm绳子。\n2. 探索\n师：比较两片叶子。\n3. 回顾\n师：分享发现。"
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, ["1. 导入\n师：拿50cm绳子。\n3. 回顾\n师：分享发现。"])
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, ["1. 探索\n师：比较两片叶子。\n2. 导入\n师：拿50cm绳子。\n3. 回顾\n师：分享发现。"])
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, ["1. 导入\n师：拿50米绳子。\n2. 探索\n师：比较两片叶子。\n3. 回顾\n师：分享发现。"])

    def test_number_that_appears_elsewhere_in_raw_is_still_a_change(self):
        raw = (
            "热身：第7次练习。\n"
            "1. 导入\n师：第10次练习。\n2. 探索\n师：比较两片叶子。\n3. 回顾\n师：分享发现。"
        )
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                raw,
                ["1. 导入\n师：第7次练习。\n2. 探索\n师：比较两片叶子。\n3. 回顾\n师：分享发现。"],
            )

    def test_activity_theme_is_limited_to_256_utf8_bytes(self):
        from app.local.prompt_bundles import CandidateInvalid, validate_candidate

        base = {
            "group_activity": {
                "theme": "汉" * 86,
                "objectives": "",
                "preparation": "",
                "key_points": "",
                "difficult_points": "",
                "process": "",
            }
        }
        with self.assertRaises(CandidateInvalid):
            validate_candidate("daily_lesson_split", base)
        base["group_activity"]["theme"] = "汉" * 85
        self.assertEqual(
            validate_candidate("daily_lesson_split", base)["group_activity"]["theme"],
            "汉" * 85,
        )

    def test_obvious_typo_punctuation_and_stray_letter_pass(self):
        fields = [
            "导入",
            "说说颜色",
            "探索",
            "比较两片叶子",
            "回顾",
            "分享发现",
        ]
        validate_split_cleanup(
            "1. 导入\n师：说说颜色。\n2. 探锁\n师：比较两片叶子。abc\n3. 回顾\n师：分享发现。",
            fields,
        )

    def test_semantic_rewrite_is_rejected(self):
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                "1. 导入\n师：说说颜色。\n2. 探索\n师：比较两片叶子。",
                ["导入", "请幼儿观察并讨论秋天的树叶颜色和形状", "探索", "完全不同的新活动"],
            )

    def test_field_order_and_unrelated_material_pass(self):
        extra = "设计意图：通过树叶比较感知秋天颜色变化，鼓励同伴分享观察结果。" * 8
        raw = (
            extra
            + "\n活动过程：1. 导入\n师：看看树叶。\n2. 探索\n师：说说颜色。\n"
            + "活动目标：认识树叶颜色。\n活动主题：秋天的树叶\n活动准备：落叶、卡纸。"
        )
        validate_split_cleanup(
            raw,
            [
                "秋天的树叶",
                "认识树叶颜色。",
                "落叶、卡纸。",
                "",
                "",
                "1. 导入\n师：看看树叶。\n2. 探索\n师：说说颜色。",
            ],
        )

    def test_legitimate_letters_kept_and_new_ones_rejected(self):
        raw = "活动主题：认识 ABC 卡\n活动准备：3 张卡纸。"
        validate_split_cleanup(raw, ["认识 ABC 卡", "3 张卡纸。"])
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, ["认识 XYZ 卡"])


class LabeledSplitExtractionTests(unittest.TestCase):
    fields = {
        "theme": "比较树叶",
        "objectives": "1. 观察树叶颜色。\n2. 比较两片叶子的形状。",
        "preparation": "1. 经验准备：观察过树叶。\n2. 物质准备：3张卡纸和50cm绳子。",
        "key_points": "观察并比较。",
        "difficult_points": "表达发现。",
        "process": "一、导入\n师：说说颜色。\n\n二、比较\n（1）拿两片叶子。\n幼：说出发现。\n三、回顾\n教师：不要越过边线。",
    }
    headings = {
        "theme": "活动主题", "objectives": "活动目标", "preparation": "活动准备",
        "key_points": "活动重点", "difficult_points": "活动难点", "process": "活动过程",
    }

    def raw(self, fields=None, *, order=None, newline="\n", colon="："):
        fields = self.fields if fields is None else fields
        return newline.join(
            self.headings[key] + colon + fields[key].replace("\n", newline)
            for key in (order or self.fields)
        )

    def test_inline_first_numbers_newlines_and_reordered_fields_are_exact(self):
        for newline in ("\n", "\r\n"):
            for colon in ("：", ":"):
                for order in (list(self.fields), list(reversed(self.fields))):
                    with self.subTest(newline=newline, colon=colon, order=order):
                        raw = self.raw(order=order, newline=newline, colon=colon)
                        expected = {key: value.replace("\n", newline) for key, value in self.fields.items()}
                        result = extract_labeled_split_fields(raw)
                        self.assertEqual(result, expected)
                        validate_split_cleanup(raw, list(result.values()))

    def test_ambiguous_missing_repeated_nested_and_extra_sections_abstain(self):
        raw = self.raw()
        cases = {
            "missing": self.raw(order=[key for key in self.fields if key != "preparation"]),
            "repeated": raw + "\n活动目标：补充目标。",
            "prefix": "教案说明\n" + raw,
            "unknown_tail": raw + "\n延伸安排：另做活动。",
            "extra_bare_tail": raw + "\n活动反思\n教师记录。",
            "numbered_extra_tail": raw + "\n七、活动反思：教师记录。",
            "numbered_bare_tail": raw + "\n七、活动反思\n教师记录。",
            "bracketed_extra_tail": raw + "\n【活动反思】\n教师记录。",
            "numbered_bracketed_tail": raw + "\n七、【活动反思】：教师记录。",
            "markdown_heading": raw + "\n# 其他安排\n教师记录。",
            "markdown_fence": raw + "\n```\n教师记录。\n```",
            "markdown_bold": raw + "\n**其他安排**：教师记录。",
            "markdown_underline": raw + "\n__其他安排__：教师记录。",
            "numbered_bold_extra": raw + "\n七、**活动反思**：教师记录。",
            "unknown_inner": raw.replace("活动准备：", "安全提示：教师检查材料。\n活动准备："),
            "numbered_nested": raw + "\n1. 活动目标：另一篇教案。",
            "parenthesized_nested": raw + "\n（一）活动过程：另一篇教案。",
        }
        for name, source in cases.items():
            with self.subTest(name=name):
                self.assertIsNone(extract_labeled_split_fields(source))
        for invalid in (None, "", 3):
            with self.subTest(invalid=invalid):
                self.assertIsNone(extract_labeled_split_fields(invalid))

    def test_theme_utf8_bound_abstains_without_truncation(self):
        fields = dict(self.fields, theme="汉" * 85)
        self.assertEqual(extract_labeled_split_fields(self.raw(fields)), fields)
        fields["theme"] += "汉"
        self.assertIsNone(extract_labeled_split_fields(self.raw(fields)))

    def test_extraction_preserves_typos_body_facts_and_unnumbered_items(self):
        fields = dict(self.fields)
        fields["objectives"] = "观察树叶眼色。\n比较树叶形状。"
        fields["preparation"] = "3张卡纸、50cm绳子、ABC卡片。"
        fields["process"] = "观察树叶。\n师：不要跨线，比较1.5米和2米的绳子。\n分享发现。"
        self.assertEqual(extract_labeled_split_fields(self.raw(fields)), fields)


class AdaptOneStepTests(unittest.TestCase):
    def test_chinese_line_numbering_one_step_change_passes(self):
        baseline = "一、导入\n师：说说颜色。\n二、探索\n师：比较两片叶子。"
        validate_adapt_change(
            baseline,
            baseline,
            "1. 导入\n师：说说颜色。\n2. 探索\n师：请找相同形状的叶子。",
        )

    def test_one_modified_step_passes(self):
        final = changed(1, "2. 探索\n师：请找两片相同形状的叶子。")
        validate_adapt_change(BASE, SAVED, final)

    def test_one_added_step_passes(self):
        final = (
            "1. 导入\n师：说说颜色。\n2. 新增安全提示\n师：先摸一摸再拿。\n"
            "3. 探索\n师：比较两片叶子。\n4. 回顾\n师：分享发现。"
        )
        validate_adapt_change(BASE, SAVED, final)

    def test_two_modified_steps_are_rejected(self):
        final = (
            "1. 导入\n师：指一指红色。\n2. 探索\n师：拿着同色叶子。\n"
            "3. 回顾\n师：分享发现。"
        )
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(BASE, SAVED, final)

    def test_pure_renumber_is_not_a_change(self):
        renumbered = "2. 导入\n师：说说颜色。\n3. 探索\n师：比较两片叶子。\n4. 回顾\n师：分享发现。"
        validate_adapt_change(BASE, SAVED, renumbered)

    def test_removal_or_reorder_is_rejected(self):
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(BASE, SAVED, "1. 导入\n师：说说颜色。")
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(
                BASE,
                SAVED,
                "1. 探索\n师：比较两片叶子。\n2. 导入\n师：说说颜色。\n3. 回顾\n师：分享发现。",
            )

    def test_unidentifiable_structure_fails(self):
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(BASE, "只有一个环节", "只改一个环节")


class RequiredAdaptationTests(unittest.TestCase):
    SAVED = (
        "一、观察\n师：每人一片叶子。\n二、整理\n师：把叶子放回原处。"
    )

    def _expanded(self, patch: dict) -> tuple[str, dict]:
        expanded, change = expand_adapt_stage_patch(patch, self.SAVED)
        assert change is not None
        return expanded["group_activity"]["process"], change

    def test_teaching_quantity_change_is_substantive(self):
        final, change = self._expanded(
            {"operation": "replace", "step_index": 1, "text": "观察\n师：每人两片叶子。"}
        )
        validate_adapt_patch_result(
            self.SAVED, final, baseline_process=self.SAVED, process_change=change
        )

    def test_teaching_duration_change_is_substantive(self):
        saved = "一、观察\n师：观察两分钟。\n二、整理\n师：收材料。"
        final, change = self._expanded_for(
            saved,
            {
                "operation": "replace",
                "step_index": 1,
                "text": "观察\n师：观察三分钟。",
            },
        )
        validate_adapt_patch_result(
            saved, final, baseline_process=saved, process_change=change
        )

    def _expanded_for(self, saved: str, patch: dict) -> tuple[str, dict]:
        expanded, change = expand_adapt_stage_patch(patch, saved)
        assert change is not None
        return expanded["group_activity"]["process"], change

    def test_format_only_copy_title_only_and_meta_are_rejected(self):
        cases = (
            {
                "operation": "replace",
                "step_index": 1,
                "text": "观察\n师：每人一片叶子！",
            },
            {
                "operation": "replace",
                "step_index": 1,
                "text": "整理\n师：把叶子放回原处。",
            },
            {
                "operation": "replace",
                "step_index": 1,
                "text": "新的观察\n师：每人一片叶子。",
            },
            {
                "operation": "replace",
                "step_index": 1,
                "text": "无需调整",
            },
            {
                "operation": "replace",
                "step_index": 1,
                "text": "本次活动无需调整",
            },
            {
                "operation": "insert",
                "after_step_index": 1,
                "text": "新标题\n师：把叶子放回原处。",
            },
        )
        for patch in cases:
            with self.subTest(patch=patch):
                final, change = self._expanded(patch)
                with self.assertRaises(DailyProcessContractError):
                    validate_adapt_patch_result(
                        self.SAVED,
                        final,
                        baseline_process=self.SAVED,
                        process_change=change,
                    )

    def test_whole_no_change_sentence_is_rejected_but_teacher_dialogue_passes(self):
        with self.assertRaises(DailyProcessContractError):
            final, change = self._expanded_for(
                self.SAVED,
                {
                    "operation": "replace",
                    "step_index": 1,
                    "text": (
                        "这个活动已完全适合本班幼儿，所有现有环节无需调整，"
                        "因此可以直接使用。"
                    ),
                },
            )
            validate_adapt_patch_result(
                self.SAVED,
                final,
                baseline_process=self.SAVED,
                process_change=change,
            )
        final, change = self._expanded_for(
            self.SAVED,
            {
                "operation": "replace",
                "step_index": 1,
                "text": (
                    "观察\n师：位置已经合适，无需调整，再闭上眼比较正反面。"
                ),
            },
        )
        validate_adapt_patch_result(
            self.SAVED, final, baseline_process=self.SAVED, process_change=change
        )

    def test_watermark_and_decoration_are_not_a_substantive_change(self):
        saved = (
            "一、观察\n师：每人一片叶子。\n本教案来自于屈老师教案网\n"
            "二、整理\n师：收材料。"
        )
        for candidate in (
            "一、观察\n师：每人一片叶子。\n二、整理\n师：收材料。",
            "一、观察\n师：每人一片叶子。\n◆◆\n本教案来自于屈老师教案网\n"
            "二、整理\n师：收材料。",
            "一、观察\n师：每人一片叶子。\n二、整理\n师：收材料。\n"
            "本教案来自于屈老师教案网",
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaises(DailyProcessContractError):
                    validate_split_adaptation_result(saved, candidate)

    def test_short_action_insert_is_accepted(self):
        saved = "一、闻花香。\n二、说一说气味。"
        final, change = self._expanded_for(
            saved,
            {
                "operation": "insert",
                "after_step_index": 1,
                "text": "闻橙皮。",
            },
        )
        validate_adapt_patch_result(
            saved, final, baseline_process=saved, process_change=change
        )

    def test_merged_split_adoption_rejects_revert_and_format_only(self):
        with self.assertRaises(DailyProcessContractError):
            validate_split_adaptation_result(self.SAVED, self.SAVED)
        with self.assertRaises(DailyProcessContractError):
            validate_split_adaptation_result(
                self.SAVED, self.SAVED.replace("。", "！")
            )
        validate_split_adaptation_result(
            self.SAVED,
            "一、观察\n师：每人两片叶子。\n二、整理\n师：把叶子放回原处。",
        )


class AdaptDependencyConsistencyTests(unittest.TestCase):
    """Repository-synthetic process text only; no teacher material."""

    SAVED = (
        "1. 导入\n师：说说颜色。\n"
        "2. 探索\n师：请幼儿完成跨跳动作。\n"
        "3. 回顾\n师：再练习跨跳动作。"
    )

    def test_canceling_a_core_action_still_required_by_unchanged_step_is_rejected(self):
        final = (
            "1. 导入\n师：说说颜色。\n"
            "2. 探索\n师：不用做跨跳动作，改做平衡走。\n"
            "3. 回顾\n师：再练习跨跳动作。"
        )
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(self.SAVED, self.SAVED, final)

    def test_added_step_canceling_a_core_action_is_rejected(self):
        final = (
            "1. 导入\n师：说说颜色。\n"
            "2. 新增提示\n师：不用做跨跳动作，改做平衡走。\n"
            "3. 探索\n师：请幼儿完成跨跳动作。\n"
            "4. 回顾\n师：再练习跨跳动作。"
        )
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(self.SAVED, self.SAVED, final)

    def test_individual_conditional_support_is_not_treated_as_cancellation(self):
        final = (
            "1. 导入\n师：说说颜色。\n"
            "2. 探索\n师：能力较弱的幼儿暂不做跨跳动作，可改走平衡线。\n"
            "3. 回顾\n师：再练习跨跳动作。"
        )
        validate_adapt_change(self.SAVED, self.SAVED, final)

    def test_optional_alternative_support_is_not_treated_as_cancellation(self):
        final = (
            "1. 导入\n师：说说颜色。\n"
            "2. 探索\n师：个别幼儿暂不做跨跳动作，可选择平衡走替代。\n"
            "3. 回顾\n师：再练习跨跳动作。"
        )
        validate_adapt_change(self.SAVED, self.SAVED, final)

    def test_local_support_wording_is_not_treated_as_cancellation(self):
        final = (
            "1. 导入\n师：说说颜色。\n"
            "2. 探索\n师：鼓励幼儿尝试，不用催促完成跨跳动作。\n"
            "3. 回顾\n师：再练习跨跳动作。"
        )
        validate_adapt_change(self.SAVED, self.SAVED, final)

    def test_emotional_support_wording_is_not_treated_as_cancellation(self):
        saved = (
            "1. 导入\n师：提醒幼儿不要着急。\n"
            "2. 探索\n师：请幼儿尝试跨跳动作。\n"
            "3. 回顾\n师：分享发现。"
        )
        final = changed(1, "2. 探索\n师：不用着急，请幼儿尝试跨跳动作。", saved)
        validate_adapt_change(saved, saved, final)

    def test_conditional_only_unchanged_clause_does_not_create_false_conflict(self):
        saved = (
            "1. 准备\n师：能力较弱的幼儿可改走平衡线。\n"
            "2. 回顾\n师：分享发现。"
        )
        final = changed(1, "2. 回顾\n师：不用走平衡线，改走直线。", saved)
        validate_adapt_change(saved, saved, final)

    def test_no_change_still_passes(self):
        validate_adapt_change(self.SAVED, self.SAVED, self.SAVED)

    def test_quantified_action_phrase_matches_unchanged_step(self):
        saved = (
            "1. 探索\n师：请翻一个前滚翻。\n"
            "2. 连贯练习\n师：翻一个前滚翻后站稳。"
        )
        final = changed(0, "1. 探索\n师：不用翻前滚翻，改爬过垫道。", saved)
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(saved, saved, final)

    def test_safety_do_not_push_is_not_a_positive_requirement(self):
        saved = (
            "1. 探索\n师：大家依次排队。\n"
            "2. 连贯练习\n师：排队时不推挤。"
        )
        final = changed(0, "1. 探索\n师：大家不要推挤，依次排队。", saved)
        validate_adapt_change(saved, saved, final)

    def test_do_not_skip_and_cannot_cancel_are_safety_reminders(self):
        saved = (
            "1. 探索\n师：请完成跨跳动作。\n"
            "2. 连贯练习\n师：请完成跨跳动作。"
        )
        for text in ("不要跳过跨跳动作。", "不能取消跨跳动作。"):
            with self.subTest(text=text):
                final = changed(0, f"1. 探索\n师：{text}", saved)
                validate_adapt_change(saved, saved, final)

    def test_unsteady_and_fearful_child_conditions_are_support(self):
        saved = (
            "1. 探索\n师：请完成跨跳动作。\n"
            "2. 连贯练习\n师：请完成跨跳动作。"
        )
        for text in (
            "动作不稳的幼儿不用做跨跳动作，可改走平衡线。",
            "对不敢尝试的幼儿，不用做跨跳动作，可改走平衡线。",
        ):
            with self.subTest(text=text):
                final = changed(0, f"1. 探索\n师：{text}", saved)
                validate_adapt_change(saved, saved, final)

    def test_exclamation_does_not_hide_cancellation(self):
        saved = (
            "1. 探索\n师：请完成跨跳动作。\n"
            "2. 连贯练习\n师：请完成跨跳动作。"
        )
        final = changed(0, "1. 探索\n师：取消跨跳动作！改走平衡线。", saved)
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(saved, saved, final)

    def test_teacher_reminder_requiring_action_remains_core(self):
        saved = (
            "1. 探索\n师：请完成跨跳动作。\n"
            "2. 连贯练习\n师：教师提醒全体幼儿完成跨跳动作。"
        )
        final = changed(0, "1. 探索\n师：不用做跨跳动作，改走平衡线。", saved)
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(saved, saved, final)

    def test_single_foot_support_does_not_become_a_cancellation(self):
        saved = (
            "1. 探索\n师：请双脚跳跃。\n"
            "2. 连贯练习\n师：请双脚跳跃。"
        )
        final = changed(0, "1. 探索\n师：不要单脚跳跃，双脚同时起落。", saved)
        validate_adapt_change(saved, saved, final)

    def test_story_object_after_negation_is_not_a_group_action(self):
        saved = (
            "1. 讲述\n师：我去找我的小毯子了，可是没找到。\n"
            "2. 小结\n师：分享发现。"
        )
        final = changed(
            1,
            "2. 小结\n师：豆豆明白了，她再也不需要小毯子了。",
            saved,
        )
        validate_adapt_change(saved, saved, final)

    def test_whole_group_material_waiver_is_still_rejected(self):
        saved = (
            "1. 操作\n师：全班使用纸张完成了记录。\n"
            "2. 分享\n师：分享发现。"
        )
        final = changed(
            1, "2. 分享\n师：全班不需要纸张了，直接讨论。", saved
        )
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(saved, saved, final)

    def test_single_character_run_cancellation_is_still_rejected(self):
        saved = (
            "1. 热身\n师：幼儿绕场跑步。\n"
            "2. 放松\n师：分享发现。"
        )
        final = changed(
            1, "2. 放松\n师：全体幼儿不再跑，改为慢走。", saved
        )
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(saved, saved, final)

    def test_single_character_jump_cancellation_is_still_rejected(self):
        saved = (
            "1. 练习\n师：幼儿连续跳跃。\n"
            "2. 放松\n师：分享发现。"
        )
        final = changed(
            1, "2. 放松\n师：教师改为不跳，只做观察。", saved
        )
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(saved, saved, final)

    def test_frequency_support_does_not_become_a_cancellation(self):
        saved = (
            "1. 探索\n师：请拍手一次。\n"
            "2. 连贯练习\n师：请拍手一次。"
        )
        final = changed(0, "1. 探索\n师：不用拍手三次，拍一次即可。", saved)
        validate_adapt_change(saved, saved, final)

class ProductionGateTests(unittest.TestCase):
    def test_gate_rejects_two_changes_and_accepts_one(self):
        from app.local.ai_task_service import validate_daily_candidate_contract
        from app.local.prompt_bundles import CandidateInvalid

        payload = {
            "process_source": SAVED,
            "split_baseline_process": BASE,
        }
        with self.assertRaises(CandidateInvalid):
            validate_daily_candidate_contract(
                "daily_process_adapt", {"process": TWO}, payload, {}
            )

        validate_daily_candidate_contract(
            "daily_process_adapt",
            {"process": changed(1, "2. 探索\n师：请找相同形状的叶子。")},
            payload,
            {},
        )

    def test_gate_rejects_one_step_that_contradicts_an_unchanged_action(self):
        from app.local.ai_task_service import validate_daily_candidate_contract
        from app.local.prompt_bundles import CandidateInvalid

        saved = (
            "1. 导入\n师：说说颜色。\n"
            "2. 探索\n师：请幼儿完成跨跳动作。\n"
            "3. 回顾\n师：再练习跨跳动作。"
        )
        candidate = changed(
            1,
            "2. 探索\n师：不用做跨跳动作，改做平衡走。",
            saved,
        )
        with self.assertRaises(CandidateInvalid):
            validate_daily_candidate_contract(
                "daily_process_adapt",
                {"process": candidate},
                {"process_source": saved, "split_baseline_process": saved},
                {},
            )


class AdaptPatchTests(unittest.TestCase):
    SAVED = "1. 导入\n师：说说颜色。\n2. 探索\n师：比较两片叶子。\n3. 回顾\n师：分享发现。"

    def test_replace_keeps_other_steps_and_returns_full_process(self):
        result = expand_adapt_patch(
            {"operation": "replace", "step_index": 2, "text": "探索\n师：请找相同形状的叶子。"},
            self.SAVED,
            self.SAVED,
        )
        self.assertEqual(
            result["process"],
            "1. 导入\n师：说说颜色。\n2. 探索\n师：请找相同形状的叶子。\n3. 回顾\n师：分享发现。",
        )

    def test_insert_after_step_and_no_change(self):
        inserted = expand_adapt_patch(
            {"operation": "insert", "after_step_index": 1, "text": "安全提示\n师：先摸一摸再拿。"},
            self.SAVED,
            self.SAVED,
        )
        self.assertEqual(
            inserted["process"],
            "1. 导入\n师：说说颜色。\n2. 安全提示\n师：先摸一摸再拿。\n3. 探索\n师：比较两片叶子。\n4. 回顾\n师：分享发现。",
        )
        self.assertEqual(
            expand_adapt_patch({"operation": "no_change"}, self.SAVED, self.SAVED),
            {"process": self.SAVED},
        )

    def test_invalid_patch_variants_are_rejected(self):
        for patch in (
            {"operation": "replace", "step_index": 0, "text": "x"},
            {"operation": "replace", "step_index": 9, "text": "x"},
            {"operation": "replace", "step_index": 2},
            {"operation": "replace", "step_index": 2, "text": "  "},
            {"operation": "replace", "step_index": 2, "text": "x", "extra": 1},
            {"operation": "insert", "after_step_index": 9, "text": "x"},
            {"operation": "insert", "after_step_index": 1},
            {"operation": "no_change", "text": "x"},
            {"operation": "unknown"},
        ):
            with self.subTest(patch=patch):
                with self.assertRaises(DailyProcessContractError):
                    expand_adapt_patch(patch, self.SAVED, self.SAVED)

    def test_patch_cannot_smuggle_multiple_steps(self):
        with self.assertRaises(DailyProcessContractError):
            expand_adapt_patch(
                {
                    "operation": "replace",
                    "step_index": 2,
                    "text": "探索\n师：新内容。\n3. 另一个环节\n师：又一段。",
                },
                self.SAVED,
                self.SAVED,
            )

    def test_old_full_process_protocol_still_passes_through(self):
        old = {"process": self.SAVED}
        self.assertEqual(expand_adapt_patch(old, self.SAVED, self.SAVED), old)

    MIXED = (
        "一、导入\r\n\r\n二、探索\r\n（1）铺纸板\r\n（2）摆纸杯\r\n\r\n三、结束\r\n"
    )

    def test_replace_preserves_mixed_hierarchy_crlf_and_blanks(self):
        result = expand_adapt_patch(
            {
                "operation": "replace",
                "step_index": 3,
                "text": "铺纸板\r\n师：请把纸板铺平。",
            },
            self.MIXED,
            self.MIXED,
        )
        expected = (
            "一、导入\r\n\r\n二、探索\r\n（1）铺纸板\r\n师：请把纸板铺平。\r\n"
            "（2）摆纸杯\r\n\r\n三、结束\r\n"
        )
        self.assertEqual(result["process"], expected)
        self.assertNotIn("\n", result["process"].replace("\r\n", ""))

    def test_insert_after_parent_preserves_children_and_shifts_only_siblings(self):
        result = expand_adapt_patch(
            {
                "operation": "insert",
                "after_step_index": 2,
                "text": "三、新环节\r\n师：一起试一试。",
            },
            self.MIXED,
            self.MIXED,
        )
        expected = (
            "一、导入\r\n\r\n二、探索\r\n（1）铺纸板\r\n（2）摆纸杯\r\n"
            "三、新环节\r\n师：一起试一试。\r\n\r\n四、结束\r\n"
        )
        self.assertEqual(result["process"], expected)
        self.assertNotIn("\n", result["process"].replace("\r\n", ""))

    def test_insert_after_child_shifts_only_same_level_siblings(self):
        result = expand_adapt_patch(
            {
                "operation": "insert",
                "after_step_index": 3,
                "text": "（2）新子项\r\n师：先摆一个。",
            },
            self.MIXED,
            self.MIXED,
        )
        expected = (
            "一、导入\r\n\r\n二、探索\r\n（1）铺纸板\r\n（2）新子项\r\n"
            "师：先摆一个。\r\n（3）摆纸杯\r\n\r\n三、结束\r\n"
        )
        self.assertEqual(result["process"], expected)
        self.assertNotIn("\n", result["process"].replace("\r\n", ""))

    def test_mixed_hierarchy_patch_cannot_inject_extra_steps(self):
        with self.assertRaises(DailyProcessContractError):
            expand_adapt_patch(
                {
                    "operation": "replace",
                    "step_index": 3,
                    "text": "铺纸板\r\n（2）注入的子项\r\n师：不应出现。",
                },
                self.MIXED,
                self.MIXED,
            )


class AdaptWireTests(unittest.TestCase):
    MIXED = (
        "一、导入\r\n\r\n二、探索\r\n（1）铺纸板\r\n（2）摆纸杯\r\n\r\n三、结束\r\n"
    )

    def test_explicit_insert_does_not_send_next_stage_title(self):
        import json

        from app.local import ai_task_service

        process = (
            "一、看头饰\n师：这是红色正方形、黄色圆形。\n"
            "二、打开第二盒\n师：这里有三角形。"
        )
        wire = ai_task_service.adapt_wire_payload(
            {
                "process_source": process,
                "grade": "middle",
                "revision_instruction": "【新增环节:1】增加按眼前头饰指认",
            }
        )
        text = json.dumps(wire, ensure_ascii=False)
        self.assertEqual(wire["anchor_step"], "看头饰")
        self.assertTrue(wire["has_next_stage"])
        self.assertNotIn("next_step", wire)
        self.assertNotIn("三角形", text)
        self.assertNotIn("打开第二盒", text)

    def test_step_index_matches_expander_and_marks_parents(self):
        from app.daily_process_contract import adapt_step_index

        steps = adapt_step_index(self.MIXED)
        self.assertEqual([item["index"] for item in steps], [1, 2, 3, 4, 5])
        self.assertEqual([item["level"] for item in steps], [1, 1, 2, 2, 1])
        self.assertTrue(steps[1]["has_children"])
        self.assertFalse(steps[2]["has_children"])
        self.assertEqual(steps[2]["title"], "铺纸板")

    def test_wire_payload_index_is_counted_in_real_serialized_size(self):
        import json

        from app.local import ai_task_service, ai_transport

        payload = {
            "process_source": self.MIXED,
            "grade": "middle",
            "split_baseline_process": self.MIXED,
        }
        enriched = ai_task_service.adapt_wire_payload(payload)
        self.assertIn("adapt_steps", enriched)
        self.assertNotIn("adapt_steps", payload)
        size = ai_task_service.serialized_request_bytes(
            task_type="daily_process_adapt",
            contract_version=1,
            output_schema={},
            guidance={},
            payload=payload,
            model="m",
        )
        body = ai_transport.build_request(
            model="m",
            system_text=ai_task_service._render_system_text(
                "daily_process_adapt", 1, {}, {}
            ),
            user_text=json.dumps(
                enriched, ensure_ascii=False, separators=(",", ":")
            ),
            json_mode=ai_transport.text_json_mode("daily_process_adapt"),
        )
        self.assertEqual(size, len(body))

    def test_adapt_system_text_has_no_full_process_conflict(self):
        import json

        from app.local import ai_task_service

        payload = json.loads(
            ai_task_service._render_system_text(
                "daily_process_adapt",
                2,
                {},
                {},
            )
        )
        contract = payload["output_contract"]
        self.assertEqual(
            contract["properties"]["operation"]["enum"],
            ["replace", "insert", "no_change"],
        )
        instructions = "\n".join(payload["instructions"])
        self.assertNotIn("输出完整过程，按", instructions)
        self.assertNotIn("按实际步骤真实换行并编号", instructions)
        self.assertIn("adapt_steps", instructions)
        self.assertIn("只写一个一级环节", instructions)
        self.assertIn("按环节索引定位", instructions)
        self.assertIn("个人指导只决定当前这一个环节", instructions)
        self.assertIn("前后依赖", instructions)
        self.assertIn("未变步骤仍要求幼儿完成的核心动作", instructions)
        self.assertIn("返回 no_change", instructions)


class NewlineAndSingleStepTests(unittest.TestCase):
    def test_single_numbered_step_can_change(self):
        validate_adapt_change(
            "1. 探索\n师：看看叶子的颜色。",
            "1. 探索\n师：看看叶子的颜色。",
            "1. 探索\n师：指一指绿色叶子。",
        )

    def test_internal_line_break_change_is_a_change(self):
        with self.assertRaises(DailyProcessContractError):
            validate_adapt_change(
                BASE,
                SAVED,
                "1. 热身\n师：站起来做示范。\n2. 探索 师：看一看。\n3. 回顾\n师：说一说。",
            )

    def test_crlf_and_lf_are_the_same(self):
        validate_adapt_change(BASE, SAVED, BASE.replace("\n", "\r\n"))


class WordWholeStepRedlineTests(unittest.TestCase):
    def test_modified_and_added_steps_are_red_as_whole_steps(self):
        final = (
            "1. 导入\n师：说说颜色。\n2. 探索\n师：请找相同形状的叶子。\n"
            "3. 新增安全提示\n师：先摸一摸。\n4. 回顾\n师：分享发现。"
        )
        result = diff_process(BASE, final, step_aware=True)
        red = "".join(run["text"] for run in result["runs"] if run["red"])
        plain = "".join(run["text"] for run in result["runs"] if not run["red"])
        self.assertIn("2. 探索\n师：请找相同形状的叶子。", red)
        self.assertIn("3. 新增安全提示\n师：先摸一摸。", red)
        self.assertNotIn("导入", red)
        self.assertIn("1. 导入\n师：说说颜色。", plain)
        self.assertIn("4. 回顾\n师：分享发现。", plain)

    def test_word_runs_are_exact_text_with_real_newlines(self):
        final = "1. 热身\n师：站起来做示范。\n2. 探索\n师：看一看。\n3. 回顾\n师：说一说。"
        result = diff_process(BASE, final, step_aware=True)
        flat = "".join(run["text"] for run in result["runs"])
        self.assertEqual(flat, final)
        self.assertNotIn("\\n", flat)

    def test_pure_renumber_has_no_red(self):
        renumbered = "2. 导入\n师：说说颜色。\n3. 探索\n师：比较两片叶子。\n4. 回顾\n师：分享发现。"
        result = diff_process(BASE, renumbered, step_aware=True)
        self.assertFalse(any(run["red"] for run in result["runs"]))

    def test_unnumbered_legacy_path_is_unchanged(self):
        result = diff_process("慢慢倒入水。", "快速倒入水。")
        red = "".join(run["text"] for run in result["runs"] if run["red"])
        self.assertEqual(red, "快速")


class DefaultWebAndBoundsTests(unittest.TestCase):
    def test_default_web_diff_keeps_old_character_behavior(self):
        final = "1. 导入\n师：指一指绿叶。\n2. 探索\n师：说说颜色。"
        result = diff_process(BASE, final)
        red = "".join(run["text"] for run in result["runs"] if run["red"])
        self.assertIn("指一指绿", red)
        self.assertNotEqual(red, "1. 导入\n师：指一指绿叶。")

    def test_step_aware_single_step_reds_the_whole_step(self):
        base = "1. 探索\n师：看看叶子的颜色。"
        final = "1. 探索\n师：指一指绿色叶子。"
        result = diff_process(base, final, step_aware=True)
        red = "".join(run["text"] for run in result["runs"] if run["red"])
        self.assertEqual(red, "1. 探索\n师：指一指绿色叶子。")

    def test_long_field_check_is_bounded(self):
        import time

        intro = "教学背景环境课程目标支架主题材料准备叙事帮助幼儿讨论交往" * 45
        field = "观察过程教师提问幼儿仔细比较秋天叶子" * 90
        teacher = field[:400] + "数" + field[401:]
        started = time.perf_counter()
        validate_split_cleanup(intro + "活动过程：" + field, [teacher])
        self.assertLess(time.perf_counter() - started, 2.0)

    def test_new_adapt_without_baseline_is_blocked_before_send(self):
        from app.local.ai_task_service import require_adapt_baseline
        from app.local.errors import LocalValidationError

        with self.assertRaises(LocalValidationError):
            require_adapt_baseline({"process_source": SAVED})


class WordSplitTemplateTests(unittest.TestCase):
    """Synthetic plain Word lesson template (2026-12-07 report).

    The pasted lesson has the name on its own first line, one grade/domain
    metadata line, the plain headings 活动目标 / 活动重难点 / 活动准备 /
    活动过程, and formatting-only Word bullets U+F06C and U+F0D8 followed by a
    tab.  Nothing here reproduces a teacher's real lesson text.
    """

    B = "\uf06c\t"
    D = "\uf0d8\t"

    def build(self, *, newline="\n", metadata="中班 科学&语言", theme="树叶的形状"):
        b, d = self.B, self.D
        lines = [
            theme,
            metadata,
            "",
            "活动目标",
            f"{b}辨认叶片。",
            f"{b}愿意观察。",
            f"{b}与同伴交流。",
            "",
            "活动重难点",
            f"{b}重点：比较叶片。",
            f"{b}难点：说出不同。",
            "",
            "活动准备",
            f"{b}课件准备：《叶片》PPT。",
            "",
            "活动过程",
            "一、展示：看一看。",
            "1.展示2张图。",
            "——猜猜看。",
            f"{d}活动建议：每次邀请2—3组。",
            "小结：有的叶片细长。",
            "二、分组找不同。",
            f"{d}活动建议：每人拿1片。",
            "小结：分享发现。",
        ]
        return newline.join(lines) + newline

    def expected(self, *, newline="\n"):
        process = newline.join(
            [
                "一、展示：看一看。",
                "1.展示2张图。",
                "师：猜猜看。",
                "活动建议：每次邀请2—3组。",
                "小结：有的叶片细长。",
                "二、分组找不同。",
                "活动建议：每人拿1片。",
                "小结：分享发现。",
            ]
        )
        return {
            "theme": "树叶的形状",
            "objectives": newline.join(["辨认叶片。", "愿意观察。", "与同伴交流。"]),
            "preparation": newline.join(["课件准备：《叶片》PPT。"]),
            "key_points": "比较叶片。",
            "difficult_points": "说出不同。",
            "process": process,
        }

    def test_word_template_extracts_six_fields_and_passes_cleanup(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=repr(newline)):
                raw = self.build(newline=newline)
                self.assertEqual(
                    extract_labeled_split_fields(raw), self.expected(newline=newline)
                )
                validate_split_cleanup(raw, list(self.expected(newline=newline).values()))

    def test_four_major_steps_with_nested_items_keep_every_line(self):
        b, d = self.B, self.D
        raw = (
            "树叶的形状\n中班 科学&语言\n\n"
            "活动目标\n"
            f"{b}辨认叶片。\n{b}愿意观察。\n{b}与同伴交流。\n\n"
            "活动重难点\n"
            f"{b}重点：比较叶片。\n{b}难点：说出不同。\n\n"
            "活动准备\n"
            f"{b}课件准备：《叶片》PPT。\n\n"
            "活动过程\n"
            "一、展示：看一看。\n"
            "1.展示2张图。\n"
            "师：猜猜看。\n"
            f"{d}活动建议：每次邀请2—3组。\n"
            "小结：有的叶片细长。\n"
            "二、分组找不同。\n"
            "1.每人拿1片。\n"
            f"{b}活动建议：先摸一摸。\n"
            "2.和同伴比一比。\n"
            "小结：分享发现。\n"
            "三、集体交流。\n"
            "1.说说自己的叶片。\n"
            f"{d}活动建议：教师重复幼儿的回答。\n"
            "小结：叶片各有不同。\n"
            "四、整理材料。\n"
            f"{d}活动建议：每组请1名幼儿收放。\n"
            "小结：材料回到原处。\n"
        )
        fields = extract_labeled_split_fields(raw)
        expected_process = (
            "一、展示：看一看。\n1.展示2张图。\n师：猜猜看。\n"
            "活动建议：每次邀请2—3组。\n小结：有的叶片细长。\n"
            "二、分组找不同。\n1.每人拿1片。\n活动建议：先摸一摸。\n"
            "2.和同伴比一比。\n小结：分享发现。\n"
            "三、集体交流。\n1.说说自己的叶片。\n"
            "活动建议：教师重复幼儿的回答。\n小结：叶片各有不同。\n"
            "四、整理材料。\n活动建议：每组请1名幼儿收放。\n"
            "小结：材料回到原处。"
        )
        self.assertIsNotNone(fields)
        self.assertEqual(fields["process"], expected_process)
        self.assertEqual(fields["preparation"], "课件准备：《叶片》PPT。")
        validate_split_cleanup(raw, list(fields.values()))

    def test_private_use_bullet_before_chinese_step_passes_both_directions(self):
        # U+F0D8 + tab directly before a 一、 step must be dropped as
        # formatting only; extraction and the fidelity gate both accept it.
        raw = self.build().replace("一、展示：看一看。", f"{self.D}一、展示：看一看。")
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertTrue(fields["process"].startswith("一、展示：看一看。"))
        validate_split_cleanup(raw, list(fields.values()))

    def test_leading_bullet_before_nested_suggestion_is_dropped_as_decoration(self):
        # U+F0D8+tab decorates a nested item here; extraction and the fidelity
        # gate must accept the cleaned text, not reject the glyph.
        raw = self.build()
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertNotIn(self.D, fields["process"])
        self.assertNotIn(self.B, fields["objectives"])
        self.assertIn("活动建议：每人拿1片。", fields["process"])
        validate_split_cleanup(raw, list(fields.values()))

    def test_cleanup_accepts_bullet_cleaned_fields_even_without_extraction(self):
        raw = self.build()
        expected = self.expected()
        # This is the fallback path's shape: the provider returns the same text
        # without the formatting bullets.  It must pass the fidelity gate.
        validate_split_cleanup(raw, list(expected.values()))

    def test_fact_number_unit_and_letter_changes_are_rejected(self):
        raw = self.build()
        expected = self.expected()
        for name, changed in {
            "key_fact": dict(expected, key_points="比较叶片的颜色。"),
            "unit": dict(expected, process=expected["process"].replace("1片", "2片")),
            "number": dict(
                expected, objectives=expected["objectives"].replace("辨认", "区分")
            ),
            "letter": dict(expected, preparation="课件准备：《树叶》PPT。"),
        }.items():
            with self.subTest(name=name):
                with self.assertRaises(DailyProcessContractError):
                    validate_split_cleanup(raw, list(changed.values()))

    def test_step_reorder_is_rejected(self):
        raw = self.build()
        expected = self.expected()
        lines = expected["process"].split("\n")
        reordered = "\n".join(lines[5:] + lines[:5])
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                raw, list(dict(expected, process=reordered).values())
            )

    def test_extra_or_ambiguous_headings_abstain(self):
        raw = self.build()
        cases = {
            "trailing_next_lesson": raw + "活动目标：另一课\n",
            "parenthesized_nested_process": raw + "（一）活动过程：另一篇教案。\n",
            "numbered_bracketed_reflection": raw + "七、【活动反思】：其他。\n",
            "bracketed_reflection": raw + "【活动反思】\n",
            "extension_label": raw + "延伸安排：另做活动。\n",
            "repeated_heading": (
                raw.replace("活动准备\n", "活动准备：\n", 1)
                + "活动准备：\n"
                + f"{self.B}备用材料。\n"
            ),
        }
        for name, source in cases.items():
            with self.subTest(name=name):
                self.assertIsNone(extract_labeled_split_fields(source))

    def test_non_grade_factual_preamble_line_abstains(self):
        raw = self.build(metadata="切记 需要3张图")
        self.assertIsNone(extract_labeled_split_fields(raw))

    def test_missing_metadata_line_still_extracts(self):
        raw = self.build().replace("中班 科学&语言\n", "")
        self.assertEqual(extract_labeled_split_fields(raw), self.expected())

    def test_theme_stays_a_single_first_line(self):
        fields = extract_labeled_split_fields(self.build())
        self.assertIsNotNone(fields)
        self.assertEqual(fields["theme"], "树叶的形状")
        self.assertNotIn("中班", fields["theme"])
        self.assertNotIn("活动目标", fields["theme"])

    def test_long_synthetic_suggestions_and_summaries_are_preserved(self):
        b = self.B
        suggestion = (
            "活动建议：" + "请教师按小组轮流邀请，关注动作较慢的幼儿，" * 8 + "不催促。"
        )
        summary = (
            "小结：" + "叶片的颜色、形状和大小都不一样，" * 8 + "可以用完整的话说。"
        )
        raw = (
            "树叶的形状\n中班 科学&语言\n活动目标\n"
            f"{b}辨认叶片。\n{b}愿意观察。\n"
            "活动重难点\n"
            f"{b}重点：比较叶片。\n{b}难点：说出不同。\n"
            "活动准备\n"
            f"{b}课件准备：《叶片》PPT。\n"
            "活动过程\n"
            "一、展示：看一看。\n"
            "1.展示2张图。\n"
            f"{b}{suggestion}\n"
            f"{b}{summary}\n"
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertIn(suggestion, fields["process"])
        self.assertIn(summary, fields["process"])
        validate_split_cleanup(raw, list(fields.values()))


class RealWordStructureTests(unittest.TestCase):
    """Synthetic 2026-12-08 report structure: no 重难点, 美术 domain, extras."""

    B = "\uf06c\t"

    def build(self, *, newline="\n", metadata="中班 美术&科学", separate_points=False):
        b = self.B
        lines = [
            "美术活动：树叶拼贴",
            metadata,
            "",
            "活动目标",
            f"{b}能观察树叶的形状和颜色。",
            f"{b}尝试用树叶拼贴图案。",
            f"{b}愿意介绍自己的作品。",
            "",
        ]
        if separate_points:
            lines.extend(
                [
                    "活动重点",
                    f"{b}观察树叶的形状。",
                    "活动难点",
                    f"{b}用完整的话介绍作品。",
                    "",
                ]
            )
        lines.extend(
            [
                "活动准备",
                "课件准备：《树叶拼贴》PPT。",
                "材料准备：各种树叶、胶棒、卡纸。",
                "",
                "活动过程",
                "一、导入",
                "1.出示树叶。",
                "——师幼提问（预设回答）：树叶像什么？",
                "小结：树叶有不同形状。",
                "活动建议：引导幼儿观察叶脉。",
                "二、创作",
                "1.选择树叶。",
                "师：你想拼什么？",
                "幼：我想拼小鱼。",
                "2.粘贴。",
                "",
                "温馨提示",
                "活动后及时洗手。",
                "活动延伸",
                "区域活动：美工区继续拼贴。",
                "日常活动",
                "散步时观察树叶。",
            ]
        )
        return newline.join(lines) + newline

    def expected_process(self, *, newline="\n"):
        return newline.join(
            [
                "一、导入",
                "1.出示树叶。",
                "师：树叶像什么？",
                "小结：树叶有不同形状。",
                "活动建议：引导幼儿观察叶脉。",
                "二、创作",
                "1.选择树叶。",
                "师：你想拼什么？",
                "幼：我想拼小鱼。",
                "2.粘贴。",
            ]
        )

    def test_missing_key_difficult_and_post_sections_are_extracted_cleanly(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=repr(newline)):
                raw = self.build(newline=newline)
                fields = extract_labeled_split_fields(raw)
                self.assertIsNotNone(fields)
                self.assertEqual(fields["theme"], "美术活动：树叶拼贴")
                self.assertEqual(fields["key_points"], "")
                self.assertEqual(fields["difficult_points"], "")
                self.assertEqual(
                    fields["objectives"],
                    newline.join(
                        [
                            "能观察树叶的形状和颜色。",
                            "尝试用树叶拼贴图案。",
                            "愿意介绍自己的作品。",
                        ]
                    ),
                )
                self.assertEqual(
                    fields["preparation"],
                    newline.join(
                        [
                            "课件准备：《树叶拼贴》PPT。",
                            "材料准备：各种树叶、胶棒、卡纸。",
                        ]
                    ),
                )
                self.assertEqual(fields["process"], self.expected_process(newline=newline))
                self.assertNotIn("温馨提示", fields["process"])
                self.assertNotIn("活动延伸", fields["process"])
                self.assertNotIn("区域活动", fields["process"])
                self.assertNotIn("日常活动", fields["process"])
                validate_split_cleanup(raw, list(fields.values()))
                validate_split_process_boundary(raw, fields["process"])

    def test_standalone_summary_label_stays_in_process(self):
        raw = self.build().replace(
            "小结：树叶有不同形状。", "小结\n树叶有不同形状。"
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertIn("小结\n树叶有不同形状。", fields["process"])
        validate_split_cleanup(raw, list(fields.values()))

    def test_metadata_variants_and_hard_line_breaks_are_robust(self):
        for metadata in ("中班 美术&科学", "中班美术&科学", "中班 美术"):
            with self.subTest(metadata=metadata):
                raw = self.build(metadata=metadata)
                self.assertIsNotNone(extract_labeled_split_fields(raw))
        hard = self.build().replace("\n", "\v")
        fields = extract_labeled_split_fields(hard)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["process"], self.expected_process())
        self.assertNotIn("\v", fields["process"])

    def test_separate_key_and_difficult_headings_are_source_bound(self):
        raw = self.build(separate_points=True)
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["key_points"], "观察树叶的形状。")
        self.assertEqual(fields["difficult_points"], "用完整的话介绍作品。")
        self.assertTrue(raw_has_explicit_key_difficult(raw))
        validate_split_cleanup(raw, list(fields.values()))

    def test_missing_points_allow_a_grounded_summary_but_not_new_facts(self):
        raw = self.build()
        self.assertFalse(raw_has_explicit_key_difficult(raw))
        validate_inferred_points(
            raw, ["观察树叶形状并用完整的话介绍作品。"]
        )
        with self.assertRaises(DailyProcessContractError):
            validate_inferred_points(raw, ["练习单脚跳10次并测量2米距离。"])
        with self.assertRaises(DailyProcessContractError):
            validate_inferred_points(raw, ["大班音乐活动：学唱新歌。"])
        with self.assertRaises(DailyProcessContractError):
            validate_inferred_points(raw, ["观察花朵的颜色。"])

    def test_provider_hierarchy_is_kept_but_extra_sections_are_not(self):
        raw = self.build()
        source = extract_labeled_split_fields(raw)
        process = "\n".join(
            [
                "一、导入",
                "1.出示树叶。",
                "师：树叶像什么？",
                "幼：像小船。",
                "小结：树叶有不同形状。",
                "活动建议：引导幼儿观察叶脉。",
                "二、创作",
                "1.选择树叶。",
                "师：你想拼什么？",
                "幼：我想拼小鱼。",
                "2.粘贴。",
            ]
        )
        candidate = {"group_activity": dict(source, process=process)}
        merged = merge_split_source_fields(source, candidate, raw)
        self.assertEqual(merged["group_activity"]["process"], process)
        validate_split_cleanup(raw, [process], tolerant=True)
        swallowed = process + "\n温馨提示\n活动后及时洗手。"
        with self.assertRaises(DailyProcessContractError):
            validate_split_process_boundary(raw, swallowed)
        merged = merge_split_source_fields(
            source,
            {"group_activity": dict(source, process=swallowed)},
            raw,
        )
        self.assertEqual(merged["group_activity"]["process"], source["process"])

    def test_formatted_dialogue_is_tolerated_but_key_numbers_still_fail(self):
        raw = self.build().replace(
            "材料准备：各种树叶、胶棒、卡纸。",
            "材料准备：各种树叶、胶棒、4张卡纸。",
        ).replace("1.出示树叶。", "1.出示3张树叶。")
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        process = (
            "一、导入\n1.出示3张树叶。\n师：树叶像什么？\n幼：像小船。\n"
            "小结：树叶有不同形状。\n活动建议：引导幼儿观察叶脉。\n"
            "二、创作\n1.选择树叶。\n师：你想拼什么？\n幼：我们一起拼小鱼吧。\n2.粘贴。"
        )
        validate_split_cleanup(raw, [process], tolerant=True)
        changed = process.replace("3张", "4张")
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, [changed], tolerant=True)

    def test_provider_process_omitting_a_step_or_reordering_is_rejected(self):
        raw = self.build()
        source = extract_labeled_split_fields(raw)
        omitted = source["process"].replace("活动建议：引导幼儿观察叶脉。\n", "")
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, [omitted], tolerant=True)
        reordered = "\n".join(
            source["process"].split("\n")[5:] + source["process"].split("\n")[:5]
        )
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, [reordered], tolerant=True)
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                raw,
                ["一、导入\n师：大班音乐活动开始。\n二、唱歌\n幼：啦啦啦。"],
                tolerant=True,
            )


class CopyrightPreambleBulletProcessTests(unittest.TestCase):
    """Synthetic real-copy layout: copyright preamble + U+F06C top stages."""

    B = "\uf06c\t"
    D = "\uf0d8\t"

    def build(self, *, copyright_line=True, hard_break=False):
        b, d = self.B, self.D
        first = "先请幼儿观察树叶的形状和颜色，说一说自己看到了什么。"
        if hard_break:
            first = "先请幼儿观察树叶的形状和颜色\n，说一说自己看到了什么。"
        lines = [
            "",
            "本内容为【演示机构】原创出品，仅供教学参考，未经授权不得复制、转载或用于其他商业用途。",
            "　　　　　　演示出版中心 演示教育基金项目",
            "",
            "秋天的树叶",
            "中班 美术&科学",
            "",
            "活动目标",
            f"{b}能观察树叶的形状和颜色。",
            f"{b}尝试用树叶拼贴图案。",
            f"{b}愿意介绍自己的作品。",
            "",
            "活动准备",
            f"{b}课件准备：《树叶拼贴》PPT。",
            f"{b}材料准备：各种树叶、胶棒、卡纸。",
            "",
            "活动过程",
            f"{b}{first}",
            "——树叶像什么？（像小船。）",
            "——叶子是什么颜色的？它像什么？（黄色，像小船。）",
            "——数一数，它有几条纹路？（五条。）",
            "——我们一起看一看。",
            "——（出示树叶）请小朋友看一看。",
            "——树叶像什么？（教师出示树叶）",
            "——树叶像什么？（重点观察）",
            "小结：树叶有不同形状。",
            f"{d}活动建议：引导幼儿观察叶脉。",
            f"{b}再请幼儿选择喜欢的树叶，尝试拼贴一个图案。",
            "——你想拼什么？（我想拼小鱼。）",
            "小结：每个作品都不一样。",
            f"{b}然后请幼儿介绍自己的作品，说一说用了哪些树叶。",
            "1. 先想好要拼的图案。",
            "2. 选择合适的树叶。",
            "1）先摆一摆。",
            "2）再贴一贴。",
            "3. 和同伴说一说。",
            f"{d}活动建议：提醒幼儿胶棒不要涂太多。",
            f"{b}最后把材料送回原处，和同伴一起整理桌面。",
            "小结：材料回到原处，桌面干干净净。",
            "",
            "温馨提示",
            "活动后及时洗手。",
            "活动延伸",
            "◆区域活动",
            "美工区继续拼贴。",
            "日常活动",
            "散步时观察树叶。",
        ]
        if not copyright_line:
            lines[1] = "仅供教学参考。"
        return "\n".join(lines) + "\n"

    def fields(self, **kwargs):
        parsed = extract_labeled_split_fields(self.build(**kwargs))
        self.assertIsNotNone(parsed)
        return parsed

    def test_copyright_preamble_is_skipped_and_top_bullets_become_stages(self):
        raw = self.build()
        fields = self.fields()
        self.assertEqual(fields["theme"], "秋天的树叶")
        self.assertEqual(fields["key_points"], "")
        self.assertEqual(fields["difficult_points"], "")
        self.assertEqual(
            fields["objectives"],
            "能观察树叶的形状和颜色。\n尝试用树叶拼贴图案。\n愿意介绍自己的作品。",
        )
        self.assertEqual(
            fields["preparation"],
            "课件准备：《树叶拼贴》PPT。\n材料准备：各种树叶、胶棒、卡纸。",
        )
        process = fields["process"]
        self.assertTrue(process.startswith("一、先请幼儿观察树叶"))
        for marker in ("二、再请幼儿", "三、然后请幼儿", "四、最后把材料"):
            self.assertIn(marker, process)
        self.assertIn("师：树叶像什么？", process)
        self.assertIn("幼：像小船。", process)
        self.assertIn("师：叶子是什么颜色的？它像什么？", process)
        self.assertIn("幼：黄色，像小船。", process)
        self.assertIn("师：数一数，它有几条纹路？", process)
        self.assertIn("幼：五条。", process)
        self.assertIn("师：我们一起看一看。", process)
        self.assertIn("师：（出示树叶）请小朋友看一看。", process)
        self.assertIn("师：树叶像什么？（教师出示树叶）", process)
        self.assertIn("师：树叶像什么？（重点观察）", process)
        self.assertNotIn("幼：出示树叶", process)
        self.assertNotIn("幼：教师出示树叶", process)
        self.assertNotIn("幼：重点观察", process)
        self.assertIn("小结：树叶有不同形状。", process)
        self.assertIn("1. 先想好要拼的图案。", process)
        self.assertIn("1）先摆一摆。", process)
        self.assertIn("活动建议：引导幼儿观察叶脉。", process)
        for tail in ("温馨提示", "活动延伸", "区域活动", "日常活动"):
            self.assertNotIn(tail, process)
        stages = process_stages(process)
        self.assertEqual(len(stages), 4)
        self.assertTrue(stages[0].title.startswith("先请幼儿观察树叶"))
        self.assertTrue(stages[1].title.startswith("再请幼儿选择"))
        self.assertTrue(stages[2].title.startswith("然后请幼儿介绍"))
        self.assertTrue(stages[3].title.startswith("最后把材料"))
        validate_split_cleanup(raw, [fields["objectives"], fields["preparation"]])
        validate_split_cleanup(raw, [process], tolerant=True)
        validate_split_process_boundary(raw, process)

    def test_hard_break_before_punctuation_is_joined(self):
        fields = self.fields(hard_break=True)
        process = fields["process"]
        self.assertIn(
            "先请幼儿观察树叶的形状和颜色，说一说自己看到了什么。",
            process,
        )
        self.assertFalse(
            any(line.lstrip().startswith("，") for line in process.splitlines())
        )

    def test_multi_line_preamble_without_copyright_marker_still_abstains(self):
        self.assertIsNone(extract_labeled_split_fields(self.build(copyright_line=False)))

    def test_model_formatting_is_kept_and_omission_is_rejected(self):
        raw = self.build()
        source = self.fields()
        candidate_process = source["process"].replace("\n", "\n\n")
        merged = merge_split_source_fields(
            source,
            {"group_activity": dict(source, process=candidate_process)},
            raw,
        )
        self.assertEqual(merged["group_activity"]["process"], candidate_process)
        without_child = "\n".join(
            line
            for line in source["process"].splitlines()
            if not line.startswith(("幼：", "幼儿："))
        )
        merged = merge_split_source_fields(
            source,
            {"group_activity": dict(source, process=without_child)},
            raw,
        )
        self.assertEqual(merged["group_activity"]["process"], source["process"])
        without_teacher = source["process"].replace("师：我们一起看一看。\n", "")
        merged = merge_split_source_fields(
            source,
            {"group_activity": dict(source, process=without_teacher)},
            raw,
        )
        self.assertEqual(merged["group_activity"]["process"], source["process"])
        omitted = source["process"].replace("1）先摆一摆。\n", "")
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, [omitted], tolerant=True)

    def test_explicit_stage_three_keeps_the_other_three_stages(self):
        source = self.fields()
        saved = source["process"]
        stages = process_stages(saved)
        self.assertEqual(len(stages), 4)
        target = stages[2]
        out = expand_adapt_patch(
            {
                "operation": "replace",
                "step_index": 3,
                "text": target.body + "\n师：请和同伴说一说你的作品。",
            },
            saved,
            saved,
            parse_explicit_adapt_instruction("【修改环节:3】补充介绍"),
        )
        final_stages = process_stages(out["process"])
        self.assertEqual(len(final_stages), 4)
        for index in (0, 1, 3):
            self.assertEqual(final_stages[index].body, stages[index].body)
        self.assertIn("师：请和同伴说一说你的作品。", out["process"])


class ExplicitStepSelectionTests(unittest.TestCase):
    SAVED = (
        "一、导入\n1.出示树叶。\n"
        "二、创作\n1.选择树叶。\n2.粘贴。\n"
        "三、整理\n1.收材料。"
    )

    def parse(self, text):
        parsed = parse_explicit_adapt_instruction(text)
        self.assertIsNotNone(parsed)
        return parsed

    def test_stage_index_uses_chinese_level_one_then_arabic_then_whole(self):
        self.assertEqual(
            [stage.title for stage in process_stages(self.SAVED)],
            ["导入", "创作", "整理"],
        )
        arabic = "1. 导入\n（1）看\n2. 探索\n（1）做"
        self.assertEqual(
            [stage.title for stage in process_stages(arabic)], ["导入", "探索"]
        )
        whole = "观察树叶。\n师：像什么？\n幼：像小船。"
        stages = process_stages(whole)
        self.assertEqual(len(stages), 1)
        self.assertEqual(stages[0].mode, "whole")

    def test_explicit_prefix_parsing_and_shape(self):
        replace = self.parse("【修改环节:2】把创作改成合作拼贴")
        self.assertEqual((replace.operation, replace.stage_index), ("replace", 2))
        self.assertEqual(replace.requirement, "把创作改成合作拼贴")
        insert = self.parse("【新增环节：0】 先做准备")
        self.assertEqual((insert.operation, insert.stage_index), ("insert", 0))
        self.assertEqual(insert.requirement, "先做准备")
        self.assertIsNone(parse_explicit_adapt_instruction("把创作改一下"))
        with self.assertRaises(DailyProcessContractError):
            parse_explicit_adapt_instruction("【修改环节:0】无效")
        with self.assertRaises(DailyProcessContractError):
            parse_explicit_adapt_instruction("【修改环节:X】无效")

    def test_replace_one_stage_preserves_other_bytes_and_gaps(self):
        saved = "一、导入\r\n\r\n二、创作\r\n1.选择树叶。\r\n2.粘贴。\r\n\r\n三、整理\r\n"
        out = expand_adapt_patch(
            {
                "operation": "replace",
                "step_index": 2,
                "text": "创作\r\n1.两人合作拼贴。\r\n师：先商量再贴。",
            },
            saved,
            saved,
            self.parse("【修改环节:2】改成合作"),
        )
        expected = (
            "一、导入\r\n\r\n二、创作\r\n1.两人合作拼贴。\r\n师：先商量再贴。\r\n\r\n"
            "三、整理\r\n"
        )
        self.assertEqual(out["process"], expected)
        self.assertNotIn("\n", out["process"].replace("\r\n", ""))

    def test_insert_renumbers_following_stages_without_red(self):
        from app.services.word_export_mapping import diff_process

        out = expand_adapt_patch(
            {
                "operation": "insert",
                "after_step_index": 1,
                "text": "观察\n1.摸一摸树叶。\n师：什么感觉？\n幼：滑滑的。",
            },
            self.SAVED,
            self.SAVED,
            self.parse("【新增环节:1】增加观察"),
        )
        expected = (
            "一、导入\n1.出示树叶。\n"
            "二、观察\n1.摸一摸树叶。\n师：什么感觉？\n幼：滑滑的。\n"
            "三、创作\n1.选择树叶。\n2.粘贴。\n"
            "四、整理\n1.收材料。"
        )
        self.assertEqual(out["process"], expected)
        runs = diff_process(self.SAVED, out["process"], step_aware=True)
        red = "".join(run["text"] for run in runs["runs"] if run["red"])
        plain = "".join(run["text"] for run in runs["runs"] if not run["red"])
        self.assertIn("观察", red)
        self.assertNotIn("三、创作", red)
        self.assertNotIn("四、整理", red)
        self.assertIn("四、整理", plain)

    def test_insert_at_zero_and_whole_unnumbered_process(self):
        out = expand_adapt_patch(
            {"operation": "insert", "after_step_index": 0, "text": "准备\n1.排队。"},
            self.SAVED,
            self.SAVED,
            self.parse("【新增环节:0】先准备"),
        )
        self.assertTrue(out["process"].startswith("一、准备\n1.排队。\n二、导入"))
        whole = "观察树叶。\n师：像什么？\n幼：像小船。"
        out = expand_adapt_patch(
            {"operation": "insert", "after_step_index": 1, "text": "整理\n1.收材料。"},
            whole,
            whole,
            self.parse("【新增环节:1】整理"),
        )
        self.assertEqual(
            out["process"], whole + "\n整理\n1.收材料。"
        )

    def test_explicit_replace_normalizes_preset_role_markers_only(self):
        out = expand_adapt_patch(
            {
                "operation": "replace",
                "step_index": 2,
                "text": (
                    "创作\n"
                    "幼（预设）：五片。\n"
                    "师（预设回应）：说得好。\n"
                    "教师(预设回答): 继续。\n"
                    "幼儿 （ 预设 ） ： 再看。\n"
                    "  幼(预设)：缩进保留。\n"
                    "师（出示图片）：看这里。\n"
                    "师：请看（预设）图片。"
                ),
            },
            self.SAVED,
            self.SAVED,
            self.parse("【修改环节:2】规范角色"),
        )
        process = out["process"]
        self.assertIn("幼：五片。", process)
        self.assertIn("师：说得好。", process)
        self.assertIn("师： 继续。", process)
        self.assertIn("幼： 再看。", process)
        self.assertIn("  幼：缩进保留。", process)
        self.assertIn("师（出示图片）：看这里。", process)
        self.assertIn("师：请看（预设）图片。", process)
        self.assertNotIn("幼（预设）", process)
        self.assertNotIn("师（预设回应）", process)
        self.assertNotIn("教师(预设回答)", process)
        stages = process_stages(process)
        saved_stages = process_stages(self.SAVED)
        self.assertEqual(len(stages), len(saved_stages))
        for index in (0, 2):
            self.assertEqual(stages[index].body, saved_stages[index].body)

    def test_explicit_insert_normalizes_preset_role_markers(self):
        out = expand_adapt_patch(
            {
                "operation": "insert",
                "after_step_index": 1,
                "text": "观察\n幼（预设）：五片。\n师（预设回应）：很好。",
            },
            self.SAVED,
            self.SAVED,
            self.parse("【新增环节:1】增加观察"),
        )
        process = out["process"]
        self.assertIn("二、观察\n幼：五片。\n师：很好。", process)
        self.assertIn("三、创作", process)
        self.assertIn("四、整理", process)
        self.assertNotIn("幼（预设）", process)

    def test_no_change_wrong_index_and_identical_replace_are_failures(self):
        cases = [
            ({"operation": "no_change"}, "【修改环节:2】改"),
            ({"operation": "replace", "step_index": 1, "text": "x"}, "【修改环节:2】改"),
            ({"operation": "insert", "after_step_index": 2, "text": "x"}, "【新增环节:1】加"),
            (
                {"operation": "replace", "step_index": 2, "text": "创作\n1.选择树叶。\n2.粘贴。"},
                "【修改环节:2】改",
            ),
        ]
        for candidate, instruction in cases:
            with self.subTest(candidate=candidate):
                with self.assertRaises(DailyProcessContractError):
                    expand_adapt_patch(
                        candidate, self.SAVED, self.SAVED, self.parse(instruction)
                    )

    def test_explicit_wire_sends_only_target_and_has_matching_size(self):
        import json

        from app.local import ai_task_service, ai_transport

        payload = {
            "process_source": self.SAVED,
            "grade": "middle",
            "split_baseline_process": self.SAVED,
            "revision_instruction": "【修改环节:2】改成合作拼贴",
        }
        wire = ai_task_service.adapt_wire_payload(payload)
        serialized = json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
        self.assertNotIn("process_source", wire)
        self.assertNotIn("split_baseline_process", wire)
        self.assertNotIn("一、导入", serialized)
        self.assertEqual(wire["step_index"], 2)
        self.assertEqual(
            wire["target_step"], "创作\n1.选择树叶。\n2.粘贴。"
        )
        self.assertNotIn("adapt_steps", wire)
        size = ai_task_service.serialized_request_bytes(
            task_type="daily_process_adapt",
            contract_version=1,
            output_schema={},
            guidance={},
            payload=payload,
            model="m",
        )
        body = ai_transport.build_request(
            model="m",
            system_text=ai_task_service._render_system_text(
                "daily_process_adapt", 1, {}, {}
            ),
            user_text=serialized,
            json_mode=True,
        )
        self.assertEqual(size, len(body))
        insert = {
            **payload,
            "revision_instruction": "【新增环节:1】增加观察",
        }
        wire = ai_task_service.adapt_wire_payload(insert)
        insert_text = json.dumps(wire, ensure_ascii=False)
        self.assertEqual(wire["after_step_index"], 1)
        self.assertEqual(wire["anchor_step"], "导入")
        self.assertTrue(wire["has_next_stage"])
        self.assertNotIn("next_step", wire)
        self.assertNotIn("创作", insert_text)


class ModelRuleTests(unittest.TestCase):
    def test_task_rules_contain_23_constraints(self):
        import json
        from app.local.ai_task_service import _render_system_text

        split = json.loads(_render_system_text("daily_lesson_split", 2, {}, {}))
        adapt = json.loads(_render_system_text("daily_process_adapt", 2, {}, {}))
        self.assertTrue(
            any("先纠正上下文能确定的明显错别字" in rule for rule in split["instructions"])
        )
        self.assertTrue(
            any("一级环节从 1 起算" in rule for rule in adapt["instructions"])
        )
        self.assertTrue(
            any("只因插入而顺延的编号由本机处理" in rule for rule in adapt["instructions"])
        )
        # Pinned v1 keeps the original baseline instructions, not v2 language.
        old_split = json.loads(
            _render_system_text("daily_lesson_split", 1, {}, {})
        )
        old_adapt = json.loads(
            _render_system_text("daily_process_adapt", 1, {}, {})
        )
        old_split_text = "\n".join(old_split["instructions"])
        old_adapt_text = "\n".join(old_adapt["instructions"])
        self.assertIn("只从教师提供的原始教案中摘取内容", old_split_text)
        self.assertNotIn("先纠正上下文能确定的明显错别字", old_split_text)
        self.assertIn("只写一个实际步骤的正文", old_adapt_text)
        self.assertNotIn("只写一个一级环节", old_adapt_text)

    def test_v1_pinned_system_text_matches_the_baseline_bytes(self):
        import hashlib
        from app.local import prompt_bundles as bundles
        from app.local.ai_task_service import _render_system_text

        expected = {
            "daily_lesson_split": (
                "e6079ecfbb328fe419a33fd41f292d93623054bd0bc3b00db4296a68c866c99b"
            ),
            "daily_process_adapt": (
                "0214c1da2e08d9456cf470763b2cbd1c597c2a8e9acbfba6c0aacc7033e95c06"
            ),
        }
        for task_type, digest in expected.items():
            bundle = max(
                (
                    item
                    for item in bundles.PROMPT_BUNDLE_MANIFEST
                    if item["task_type"] == task_type
                    and item["contract_version"] == 1
                ),
                key=lambda item: item["default_revision"],
            )
            text = _render_system_text(
                task_type,
                1,
                bundle["output_schema_json"],
                bundle["guidance_defaults_json"],
            )
            self.assertEqual(
                hashlib.sha256(text.encode("utf-8")).hexdigest(), digest
            )


if __name__ == "__main__":
    unittest.main()
