"""Synthetic 2026-12-09 textbook split contract tests.

The two real middle-class textbooks reported on 2026-12-08 are not in this
repository.  Every lesson below is synthetic: a numbered item title, bare
目标 / 准备 / 重难点分析 / 过程 / 建议 headings, full-width Arabic stage
numbers, ● operation lines, 师/幼 speech and a 建议 tail.  No teacher text,
model reply, account or database is copied here.
"""

from __future__ import annotations

import unittest

from app.daily_process_contract import (
    DailyProcessContractError,
    extract_labeled_split_fields,
    merge_split_source_fields,
    raw_has_explicit_key_difficult,
    validate_split_cleanup,
    validate_split_process_boundary,
)


BASIC = """基本活动1　认识颜色
目标
1．能说出三种颜色。
2．愿意参与游戏。
准备
1．红、黄、蓝卡片各3张。
2．记录表人手一份。
重难点分析
1．重点：说出三种颜色。
2．难点：按颜色分类。
过程
１．导入
●出示颜色卡片
——教师：小朋友们，这是什么颜色？
●提问：红色和黄色，哪个更亮？
２．游戏
●幼儿操作
——幼儿：红色。
３．整理
●收放卡片
建议
教学变式：可换成形状卡片。
活动延伸：在美工区继续分类。
领域渗透：与数学领域结合。
"""

OTHER = """其他活动2　快乐搭建
目标
1．尝试用积木搭出简单的桥。
2．愿意和同伴合作。
准备
1．清水积木若干。
2．桥的图片3张。
重难点分析
1．重点：搭出桥面。
2．难点：合作连接桥墩。
过程
1．谈话导入
——教师：你见过什么样的桥？（我看见过石拱桥。）
●提问：桥面上可以走什么？
2．搭建
●幼儿分组搭建
——幼儿：我们搭了一座长桥。
3．分享
●介绍作品
建议
教学变式：可提供纸杯。
活动延伸：区域活动继续搭建。
领域渗透：与科学领域结合。
"""

BASIC_PROCESS = """一、导入
●出示颜色卡片
师：小朋友们，这是什么颜色？
师：红色和黄色，哪个更亮？
二、游戏
●幼儿操作
幼：红色。
三、整理
●收放卡片"""

OTHER_PROCESS = """一、谈话导入
师：你见过什么样的桥？
幼：我看见过石拱桥。
师：桥面上可以走什么？
二、搭建
●幼儿分组搭建
幼：我们搭了一座长桥。
三、分享
●介绍作品"""


class TextbookSplitExtractionTests(unittest.TestCase):
    def test_basic_activity_extracts_six_source_bound_fields(self):
        fields = extract_labeled_split_fields(BASIC)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["theme"], "认识颜色")
        self.assertEqual(
            fields["objectives"],
            "1．能说出三种颜色。\n2．愿意参与游戏。",
        )
        self.assertEqual(
            fields["preparation"],
            "1．红、黄、蓝卡片各3张。\n2．记录表人手一份。",
        )
        self.assertEqual(fields["key_points"], "说出三种颜色。")
        self.assertEqual(fields["difficult_points"], "按颜色分类。")
        self.assertEqual(fields["process"], BASIC_PROCESS)

    def test_other_activity_extracts_and_excludes_the_suggestion_tail(self):
        fields = extract_labeled_split_fields(OTHER)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["theme"], "快乐搭建")
        self.assertEqual(fields["process"], OTHER_PROCESS)
        for tail in ("建议", "教学变式", "活动延伸", "领域渗透", "纸杯", "科学领域"):
            self.assertNotIn(tail, fields["process"])

    def test_process_keeps_stage_layers_operations_and_speech(self):
        fields = extract_labeled_split_fields(BASIC)
        self.assertIsNotNone(fields)
        process = fields["process"]
        self.assertEqual(process.count("\n") + 1, 9)
        self.assertIn("一、导入", process)
        self.assertIn("二、游戏", process)
        self.assertIn("三、整理", process)
        self.assertIn("●出示颜色卡片", process)
        self.assertIn("●幼儿操作", process)
        self.assertIn("师：小朋友们，这是什么颜色？", process)
        self.assertIn("师：红色和黄色，哪个更亮？", process)
        self.assertIn("幼：红色。", process)

    def test_direct_speech_with_parenthetical_answer_is_split_without_new_words(self):
        fields = extract_labeled_split_fields(OTHER)
        self.assertIsNotNone(fields)
        self.assertIn("师：你见过什么样的桥？", fields["process"])
        self.assertIn("幼：我看见过石拱桥。", fields["process"])
        self.assertNotIn("我看见过石拱桥", fields["preparation"])

    def test_crlf_and_full_width_numbers_are_preserved_as_newline_style(self):
        raw = BASIC.replace("\n", "\r\n")
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertTrue(fields["process"].startswith("一、导入\r\n"))
        self.assertIn("\r\n师：小朋友们", fields["process"])
        validate_split_cleanup(raw, [fields["process"]], tolerant=True)

        bom_fields = extract_labeled_split_fields("\ufeff" + BASIC)
        self.assertIsNotNone(bom_fields)
        self.assertEqual(bom_fields["theme"], "认识颜色")

    def test_missing_suggestion_heading_uses_known_tail_as_boundary(self):
        cases = {
            "subheading": BASIC.replace(
                "建议\n教学变式：可换成形状卡片。\n",
                "教学变式：可换成形状卡片。\n",
            ),
            "inline_suggestion": BASIC.replace(
                "建议\n教学变式：可换成形状卡片。\n",
                "建议：可换成形状卡片。\n教学变式：可换成形状卡片。\n",
            ),
        }
        for name, raw in cases.items():
            with self.subTest(name=name):
                fields = extract_labeled_split_fields(raw)
                self.assertIsNotNone(fields)
                for tail in ("建议", "教学变式", "可换成形状卡片"):
                    self.assertNotIn(tail, fields["process"])
                validate_split_cleanup(raw, [fields["process"]], tolerant=True)
                validate_split_process_boundary(raw, fields["process"])

    def test_common_heading_aliases_are_still_unambiguous(self):
        raw = BASIC.replace("重难点分析\n", "重难点\n").replace(
            "建议\n", "活动建议\n"
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["key_points"], "说出三种颜色。")
        self.assertNotIn("教学变式", fields["process"])
        validate_split_cleanup(raw, [fields["process"]], tolerant=True)

        chinese_points = BASIC.replace(
            "1．重点：说出三种颜色。\n2．难点：按颜色分类。\n",
            "一、重点：说出三种颜色。\n二、难点：按颜色分类。\n",
        )
        fields = extract_labeled_split_fields(chinese_points)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["key_points"], "说出三种颜色。")
        self.assertEqual(fields["difficult_points"], "按颜色分类。")

        punctuated_title = BASIC.replace("基本活动1　", "基本活动１：")
        fields = extract_labeled_split_fields(punctuated_title)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["theme"], "认识颜色")

    def test_multiple_lessons_duplicate_missing_or_reordered_sections_abstain(self):
        missing_preparation = BASIC.replace(
            "准备\n1．红、黄、蓝卡片各3张。\n2．记录表人手一份。\n", ""
        )
        missing_title = BASIC.split("\n", 1)[1]
        duplicate_target = BASIC.replace(
            "准备\n", "目标\n1．另一个目标。\n准备\n", 1
        )
        out_of_order = BASIC.replace(
            "准备\n1．红、黄、蓝卡片各3张。\n2．记录表人手一份。\n"
            "重难点分析\n1．重点：说出三种颜色。\n2．难点：按颜色分类。\n",
            "重难点分析\n1．重点：说出三种颜色。\n2．难点：按颜色分类。\n"
            "准备\n1．红、黄、蓝卡片各3张。\n2．记录表人手一份。\n",
        )
        extra_point = BASIC.replace(
            "2．难点：按颜色分类。\n",
            "2．难点：按颜色分类。\n3．重点：额外补充。\n",
        )
        swapped_points = BASIC.replace(
            "1．重点：说出三种颜色。\n2．难点：按颜色分类。\n",
            "1．难点：按颜色分类。\n2．重点：说出三种颜色。\n",
        )
        tail_lesson = BASIC + "\n目标\n1．另一课目标。\n"
        cases = {
            "multiple_lessons": BASIC + "\n" + OTHER,
            "missing_preparation": missing_preparation,
            "missing_title": missing_title,
            "duplicate_target": duplicate_target,
            "out_of_order": out_of_order,
            "extra_point": extra_point,
            "swapped_points": swapped_points,
            "tail_lesson": tail_lesson,
        }
        for name, raw in cases.items():
            with self.subTest(name=name):
                self.assertIsNone(extract_labeled_split_fields(raw))
                with self.assertRaises(DailyProcessContractError):
                    validate_split_cleanup(raw, ["任意候选文本。"])

    def test_existing_word_and_colon_lessons_still_extract(self):
        word = (
            "树叶\n中班 科学&语言\n\n"
            "活动目标\n辨认叶片。\n"
            "活动准备\n课件准备：《叶片》PPT。\n"
            "活动过程\n一、展示\n——猜猜看。\n"
        )
        word_fields = extract_labeled_split_fields(word)
        self.assertIsNotNone(word_fields)
        self.assertEqual(word_fields["theme"], "树叶")
        self.assertIn("师：猜猜看。", word_fields["process"])

        labeled = (
            "活动主题：比较树叶\n"
            "活动目标：观察树叶。\n"
            "活动准备：树叶若干。\n"
            "活动重点：观察。\n"
            "活动难点：比较。\n"
            "活动过程：一、导入\n师：看看树叶。"
        )
        labeled_fields = extract_labeled_split_fields(labeled)
        self.assertIsNotNone(labeled_fields)
        self.assertEqual(labeled_fields["theme"], "比较树叶")
        self.assertEqual(labeled_fields["key_points"], "观察。")


class TextbookMissingFieldAndTailTests(unittest.TestCase):
    """Synthetic 2026-12-09 follow-up: empty labels, 缺项, tails, inline 目标."""

    def build(
        self,
        *,
        points: str = (
            "重难点分析\n"
            "1．重点：能说出两种颜色。\n"
            "2．难点：\n"
            "●能按颜色分类。\n"
            "●能有序操作。\n"
        ),
        tail: str = (
            "建议\n"
            "1．教学变式：可换成形状卡片。\n"
            "2．活动延伸：\n"
            "●在美工区继续分类。\n"
            "3．领域渗透：与数学领域结合。\n"
        ),
        objectives: str = (
            "目标\n"
            "1．能说出两种颜色。\n"
            "2．能按颜色分类。\n"
        ),
    ):
        return (
            "基本活动1　会变的颜色\n"
            + objectives
            + "准备\n"
            "1．红、黄、蓝卡片各3张。\n"
            + points
            + "过程\n"
            "1．导入\n"
            "●出示颜色卡片\n"
            "——教师：这是什么颜色？\n"
            "2．操作\n"
            "●幼儿分类\n"
            + tail
        )

    def test_empty_difficult_label_uses_following_operation_bullets(self):
        raw = self.build()
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["key_points"], "能说出两种颜色。")
        self.assertEqual(
            fields["difficult_points"], "能按颜色分类。\n能有序操作。"
        )
        self.assertNotIn("建议", fields["process"])
        self.assertNotIn("教学变式", fields["process"])
        validate_split_cleanup(
            raw, [fields["key_points"], fields["difficult_points"]]
        )
        validate_split_cleanup(raw, [fields["process"]], tolerant=True)
        validate_split_process_boundary(raw, fields["process"])
        self.assertTrue(raw_has_explicit_key_difficult(raw))
        from app.local import ai_task_service

        ai_task_service.validate_daily_candidate_contract(
            "daily_lesson_split", {"group_activity": fields}, {"raw_lesson_plan": raw}, {}
        )

    def test_only_key_point_keeps_difficult_empty_and_uses_missing_contract(self):
        raw = self.build(
            points="重难点分析\n1．重点：能说出两种颜色。\n"
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["key_points"], "能说出两种颜色。")
        self.assertEqual(fields["difficult_points"], "")
        self.assertTrue(raw_has_explicit_key_difficult(raw))
        candidate = {
            "group_activity": dict(
                fields,
                difficult_points="能按颜色分类。",
                process=fields["process"],
            )
        }
        merged = merge_split_source_fields(fields, candidate, raw)
        self.assertEqual(merged["group_activity"]["difficult_points"], "")
        from app.local import ai_task_service

        ai_task_service.validate_daily_candidate_contract(
            "daily_lesson_split", merged, {"raw_lesson_plan": raw}, {}
        )

    def test_missing_key_difficult_section_uses_grounded_candidate_summary(self):
        raw = self.build(points="")
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["key_points"], "")
        self.assertEqual(fields["difficult_points"], "")
        self.assertFalse(raw_has_explicit_key_difficult(raw))
        candidate = {
            "group_activity": dict(
                fields,
                key_points="能说出两种颜色。",
                difficult_points="能按颜色分类。",
                process=fields["process"],
            )
        }
        merged = merge_split_source_fields(fields, candidate, raw)
        self.assertEqual(
            merged["group_activity"]["key_points"], "能说出两种颜色。"
        )
        self.assertEqual(
            merged["group_activity"]["difficult_points"], "能按颜色分类。"
        )
        from app.local import ai_task_service

        ai_task_service.validate_daily_candidate_contract(
            "daily_lesson_split", merged, {"raw_lesson_plan": raw}, {}
        )

    def test_numbered_suggestion_tail_ends_process_without_advice_heading(self):
        raw = self.build(
            tail=(
                "1．教学变式：可换成形状卡片。\n"
                "2．活动延伸：\n"
                "●在美工区继续分类。\n"
                "3．领域渗透：与数学领域结合。\n"
            )
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertTrue(fields["process"].endswith("●幼儿分类"))
        for tail in ("教学变式", "活动延伸", "领域渗透", "形状卡片"):
            self.assertNotIn(tail, fields["process"])
        validate_split_cleanup(raw, [fields["process"]], tolerant=True)
        validate_split_process_boundary(raw, fields["process"])

    def test_appendix_after_advice_is_not_part_of_process(self):
        raw = self.build(
            tail=(
                "建议\n"
                "1．教学变式：可换成形状卡片。\n"
                "附歌曲：\n"
                "会变的颜色\n"
                "红黄蓝，真好看。\n"
            )
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        for tail in ("附歌曲", "红黄蓝"):
            self.assertNotIn(tail, fields["process"])
        validate_split_process_boundary(raw, fields["process"])

    def test_glued_inline_target_is_recognized_narrowly(self):
        for first_line in (
            "目标按形状把纸卡放进对应的盒子。",
            "目标：按形状把纸卡放进对应的盒子。",
        ):
            with self.subTest(first_line=first_line[:6]):
                raw = self.build(
                    objectives=(
                        first_line + "\n"
                        "2．小组轮流交换纸卡，并检查盒子上的形状标记。\n"
                    )
                )
                fields = extract_labeled_split_fields(raw)
                self.assertIsNotNone(fields)
                self.assertTrue(
                    fields["objectives"].startswith(
                        "按形状把纸卡放进对应的盒子"
                    )
                )
                self.assertIn("2．小组轮流交换纸卡", fields["objectives"])
                validate_split_cleanup(raw, [fields["objectives"]])
                from app.local import ai_task_service

                ai_task_service.validate_daily_candidate_contract(
                    "daily_lesson_split",
                    {"group_activity": fields},
                    {"raw_lesson_plan": raw},
                    {},
                )

    def test_ambiguous_inline_target_abstains(self):
        raw = self.build(
            objectives=(
                "目标知道第一件事。\n"
                "目标知道第二件事。\n"
                "2．能分辨行为。\n"
            )
        )
        self.assertIsNone(extract_labeled_split_fields(raw))

    def test_parenthetical_child_description_stays_with_teacher(self):
        raw = self.build().replace(
            "——教师：这是什么颜色？",
            "——教师：这是什么颜色？（幼儿边看边说。）",
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertIn("（幼儿边看边说。）", fields["process"])
        self.assertNotIn("幼：", fields["process"])
        validate_split_cleanup(raw, [fields["process"]], tolerant=True)

    def test_empty_teacher_prompt_line_keeps_following_questions(self):
        raw = self.build().replace(
            "●出示颜色卡片\n——教师：这是什么颜色？",
            "●出示颜色卡片\n●教师提问：\n——这是什么颜色？\n——还有什么颜色？",
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertIn("师：这是什么颜色？", fields["process"])
        self.assertIn("师：还有什么颜色？", fields["process"])
        validate_split_cleanup(raw, [fields["process"]], tolerant=True)

    def test_quotes_in_answers_are_preserved_and_notes_are_not_invented(self):
        raw = self.build().replace(
            "——教师：这是什么颜色？",
            "——教师：这是什么颜色？（“红色”。）\n"
            "——教师：为什么？（幼儿说：“因为像太阳”。）",
        )
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        self.assertIn("幼：“红色”。", fields["process"])
        self.assertIn("（幼儿说：“因为像太阳”。）", fields["process"])
        self.assertNotIn("幼：“因为像太阳”", fields["process"])
        validate_split_cleanup(raw, [fields["process"]], tolerant=True)

    def test_second_lesson_glued_to_previous_paragraph_still_abstains(self):
        raw = self.build() + (
            "故事结尾#### 其他活动1　运积木\n"
            "目标\n"
            "1．能按标记拿取物品。\n"
            "准备\n"
            "1．标记图人手一份。\n"
            "重难点分析\n"
            "1．重点：按标记拿取物品。\n"
            "2．难点：对照检查。\n"
            "过程\n"
            "1．运积木。\n"
            "●幼儿操作。\n"
        )
        self.assertIsNone(extract_labeled_split_fields(raw))
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(raw, ["任意候选文本。"])


class TextbookSplitValidationTests(unittest.TestCase):
    def source(self, raw=BASIC):
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        return fields

    def test_source_fields_pass_strict_and_tolerant_checks(self):
        fields = self.source()
        validate_split_cleanup(
            BASIC,
            [
                fields["objectives"],
                fields["preparation"],
                fields["key_points"],
                fields["difficult_points"],
            ],
        )
        validate_split_cleanup(BASIC, [fields["process"]], tolerant=True)
        validate_split_process_boundary(BASIC, fields["process"])
        self.assertTrue(raw_has_explicit_key_difficult(BASIC))

    def test_changed_teacher_or_child_speech_is_rejected(self):
        fields = self.source()
        changed_teacher = fields["process"].replace(
            "这是什么颜色？", "这是什么形状？"
        )
        added_child = fields["process"] + "\n幼：蓝色。"
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(BASIC, [changed_teacher], tolerant=True)
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(BASIC, [added_child], tolerant=True)

    def test_omitted_operation_reordered_stage_or_changed_number_is_rejected(self):
        fields = self.source()
        omitted = fields["process"].replace("●幼儿操作\n", "")
        reordered = "\n".join(
            fields["process"].split("\n")[5:]
            + fields["process"].split("\n")[:5]
        )
        changed_number = fields["process"].replace("红色。", "蓝色。")
        for candidate in (omitted, reordered, changed_number):
            with self.subTest(candidate=candidate[:20]):
                with self.assertRaises(DailyProcessContractError):
                    validate_split_cleanup(BASIC, [candidate], tolerant=True)

    def test_changed_explicit_key_or_difficult_is_rejected(self):
        fields = self.source()
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(BASIC, ["记住三种颜色。"])
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(BASIC, ["按形状分类。"])

    def test_swallowed_suggestion_is_rejected_by_the_process_boundary(self):
        fields = self.source()
        swallowed = fields["process"] + "\n建议\n教学变式：可换成形状卡片。"
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(BASIC, [swallowed], tolerant=True)
        with self.assertRaises(DailyProcessContractError):
            validate_split_process_boundary(BASIC, swallowed)
        merged = merge_split_source_fields(
            fields,
            {"group_activity": dict(fields, process=swallowed)},
            BASIC,
        )
        self.assertEqual(merged["group_activity"]["process"], fields["process"])
        self.assertNotIn("教学变式", merged["group_activity"]["process"])

    def test_sloppy_provider_is_replaced_by_source_fields(self):
        source = self.source()
        candidate = {
            "group_activity": {
                "theme": "认识颜色",
                "objectives": "活动目标：1. 能说出三种颜色。\n2. 愿意参与游戏。",
                "preparation": "1. 红、黄、蓝卡片各3张。\n2. 记录表人手一份。",
                "key_points": "说出三种颜色。",
                "difficult_points": "按颜色分类。",
                "process": (
                    "1. 导入\n师：小朋友们，这是什么颜色？\n"
                    "师：红色和黄色，哪个更亮？\n2. 游戏\n幼：红色。"
                ),
            }
        }
        merged = merge_split_source_fields(source, candidate, BASIC)
        self.assertEqual(merged["group_activity"]["theme"], source["theme"])
        self.assertEqual(
            merged["group_activity"]["objectives"], source["objectives"]
        )
        self.assertEqual(
            merged["group_activity"]["preparation"], source["preparation"]
        )
        self.assertEqual(merged["group_activity"]["process"], source["process"])
        validate_split_cleanup(
            BASIC,
            [
                merged["group_activity"]["objectives"],
                merged["group_activity"]["preparation"],
                merged["group_activity"]["key_points"],
                merged["group_activity"]["difficult_points"],
            ],
        )
        validate_split_cleanup(
            BASIC, [merged["group_activity"]["process"]], tolerant=True
        )

    def test_faithful_provider_reflow_is_kept(self):
        source = self.source()
        candidate_process = source["process"].replace("\n", "\n\n")
        merged = merge_split_source_fields(
            source,
            {"group_activity": dict(source, process=candidate_process)},
            BASIC,
        )
        self.assertEqual(
            merged["group_activity"]["process"], candidate_process
        )

    def test_provider_collapsing_stage_and_operation_keeps_source_layering(self):
        source = self.source()
        collapsed = source["process"].replace(
            "一、导入\n●出示颜色卡片", "一、导入●出示颜色卡片"
        )
        merged = merge_split_source_fields(
            source,
            {"group_activity": dict(source, process=collapsed)},
            BASIC,
        )
        self.assertEqual(merged["group_activity"]["process"], source["process"])

    def test_faithful_arabic_numbering_is_kept(self):
        source = self.source()
        candidate_process = (
            source["process"]
            .replace("一、", "1. ")
            .replace("二、", "2. ")
            .replace("三、", "3. ")
        )
        merged = merge_split_source_fields(
            source,
            {"group_activity": dict(source, process=candidate_process)},
            BASIC,
        )
        self.assertEqual(
            merged["group_activity"]["process"], candidate_process
        )
        validate_split_cleanup(BASIC, [candidate_process], tolerant=True)

    def test_final_generation_gate_accepts_merged_source_and_rejects_hallucination(self):
        from app.local import ai_task_service
        from app.local.prompt_bundles import CandidateInvalid

        source = self.source()
        sloppy = {
            "group_activity": dict(
                source,
                process="1. 导入\n师：这是什么颜色？\n2. 游戏\n幼：红色。",
            )
        }
        merged = merge_split_source_fields(source, sloppy, BASIC)
        ai_task_service.validate_daily_candidate_contract(
            "daily_lesson_split", merged, {"raw_lesson_plan": BASIC}, {}
        )
        with self.assertRaises(CandidateInvalid):
            ai_task_service.validate_daily_candidate_contract(
                "daily_lesson_split",
                sloppy,
                {"raw_lesson_plan": BASIC},
                {},
            )
        with self.assertRaises(CandidateInvalid):
            ai_task_service.validate_daily_candidate_contract(
                "daily_lesson_split",
                merged,
                {"raw_lesson_plan": BASIC + "\n" + OTHER},
                {},
            )


if __name__ == "__main__":
    unittest.main()
