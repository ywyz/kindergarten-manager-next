"""Synthetic 2026-12-09 expanded textbook and Word split cases.

Every lesson below is invented for this file.  No real textbook body, teacher
material, account, key or model reply is copied here.  These tests use only the
pure contract functions: no network, database or AI request.

The Word group covers a two-character title, grade/domain metadata,
objectives/preparation/process, private-use and ordinary list bullets, no
key/difficult section, material-internal labels, an activity extension and a
poem appendix with the same title.  The textbook group covers "基本活动" and
"开学活动" layouts.  The remaining groups check duplicate-lesson and fabricated
process rejection.
"""

from __future__ import annotations

import unittest

from app.daily_process_contract import (
    DailyProcessContractError,
    extract_labeled_split_fields,
    raw_has_explicit_key_difficult,
    validate_split_cleanup,
    validate_split_process_boundary,
)

WORD_PRIVATE = """拾叶
中班 科学&语言

活动目标
1．能观察叶片的颜色和形状。
2．愿意和同伴交流发现。

活动准备
1．各种树叶若干。
2．放大镜6个。
3．记录纸人手一份。

活动过程
\uf06c一、观察树叶
\uf0d8看一看树叶是什么颜色。
\uf0d8摸一摸树叶是什么形状。
——教师：你发现了什么？
——幼儿：叶子是绿色的。
\uf06c二、比较树叶
\uf0d8把相同的树叶放在一起。
——教师：这两片叶子哪里一样？
——幼儿：它们都是长长的。

活动延伸
\uf0d8在美工区用树叶拼画。

附录
拾叶
红叶子，黄叶子，
片片落下像小船。
"""

WORD_SYMBOLS = WORD_PRIVATE.replace("\uf06c", "●").replace("\uf0d8", "◆")

TEXTBOOK_BASIC = """基本活动1　拾叶
目标
1．能观察叶片的颜色和形状。
2．愿意和同伴交流发现。
准备
1．各种树叶若干。
2．放大镜6个。
3．记录纸人手一份。
过程
1．观察树叶
●看一看树叶是什么颜色。
●摸一摸树叶是什么形状。
——教师：你发现了什么？
——幼儿：叶子是绿色的。
2．比较树叶
●把相同的树叶放在一起。
——教师：这两片叶子哪里一样？
——幼儿：它们都是长长的。
建议
1．活动延伸：在美工区用树叶拼画。
附歌曲：
拾叶
红叶子，黄叶子，
片片落下像小船。
"""

TEXTBOOK_L = TEXTBOOK_BASIC.replace("基本活动1　拾叶", "基本活动L　拾叶", 1)
TEXTBOOK_OPEN = TEXTBOOK_BASIC.replace("基本活动1　拾叶", "开学活动　拾叶", 1)
TEXTBOOK_TWO = (
    TEXTBOOK_BASIC
    + "\n基本活动2　运树叶\n"
    "目标\n"
    "1．能平稳搬运树叶。\n"
    "准备\n"
    "1．小篮子2个。\n"
    "过程\n"
    "1．运树叶\n"
    "●幼儿排队搬运。\n"
    "建议\n"
    "1．活动延伸：在户外继续搬运。\n"
)
WORD_TWO = WORD_PRIVATE + "\n" + WORD_SYMBOLS

MIN_WORD = """看叶
中班 语言

活动目标
能说出圆盘照片上的图案。
活动准备
课件准备：圆盘照片。
纸面教具：圆形卡片8张。
活动过程
一、观察
——教师：圆盘照片上有什么？
——幼儿：有圆形。
附录
看叶
圆片片，圆片片，
排成一列小火车。
"""
MIN_WORD_MATERIAL = MIN_WORD.replace("纸面教具：", "材料准备：", 1)
MIN_WORD_INLINE = MIN_WORD.replace(
    "纸面教具：圆形卡片8张。",
    "纸面教具：圆形卡片8张。（区域活动）（家园共育）",
    1,
)
MIN_WORD_NO_COLON = MIN_WORD.replace(
    "纸面教具：圆形卡片8张。",
    "纸面教具：圆形卡片8张。\n"
    "（区域活动）美工区投放圆形卡片。\n"
    "（家园共育）请家长一起找圆形。",
    1,
)
MIN_WORD_PARENS = MIN_WORD.replace(
    "纸面教具：圆形卡片8张。",
    "纸面教具：圆形卡片8张。\n"
    "（区域活动）：美工区投放圆形卡片。\n"
    "（家园共育）：请家长一起找圆形。",
    1,
)
MIN_PREP = "课件准备：圆盘照片。\n纸面教具：圆形卡片8张。"
MIN_PREP_MATERIAL = MIN_PREP.replace("纸面教具：", "材料准备：", 1)
MIN_PREP_INLINE = MIN_PREP + "（区域活动）（家园共育）"
MIN_PREP_NO_COLON = (
    MIN_PREP
    + "\n（区域活动）美工区投放圆形卡片。"
    + "\n（家园共育）请家长一起找圆形。"
)
MIN_PREP_PARENS = (
    MIN_PREP
    + "\n（区域活动）：美工区投放圆形卡片。"
    + "\n（家园共育）：请家长一起找圆形。"
)

INLINE_ATTACH = """基本活动1　拾叶
目标
1．能观察叶片的颜色和形状。
2．愿意和同伴交流发现。
准备
1．各种树叶若干。
2．放大镜6个。
过程
1．观察
●看一看树叶是什么颜色。
——教师：你发现了什么？
——幼儿：叶子是绿色的。
2．整理
●把树叶放回原处。
——教师：请小朋友收好材料。附：家长日程
1．请家长准备小篮子。
2．请家长和幼儿一起捡树叶。
"""

TWO_PROCESS_MIXED = """基本活动1　拾叶
目标
1．能观察叶片的颜色和形状。
2．愿意和同伴交流发现。
准备
1．各种树叶若干。
2．放大镜6个。
过程
1．观察
●看一看树叶是什么颜色。
——教师：你发现了什么？
——幼儿：叶子是绿色的。
2．整理
●把树叶放回原处。
过程
1．比较
●比一比两片树叶。
——教师：它们哪里不一样？
——幼儿：一片大一片小。
2．分类
●把树叶分成两堆。
——教师：可以怎么分？
——幼儿：按颜色分。
"""

TWO_PROCESS_FIRST = """基本活动1　拾叶
目标
1．能观察叶片的颜色和形状。
2．愿意和同伴交流发现。
准备
1．各种树叶若干。
2．放大镜6个。
过程
1．观察
●看一看树叶是什么颜色。
——教师：你发现了什么？
——幼儿：叶子是绿色的。
2．整理
●把树叶放回原处。
"""

TYPO_STEPS = "\n".join(
    f"●第{i}次操作\n——教师：请幼几把第{i}片叶子放好。\n——幼儿：放好了。"
    for i in range(1, 13)
)
WORD_TYPO = f"""拾叶
中班 语言

活动目标
能说出圆盘照片上的图案。
活动准备
课件准备：圆盘照片。
材料准备：圆形卡片8张。
活动过程
一、观察
{TYPO_STEPS}
"""

EXPECTED_OBJECTIVES = "1．能观察叶片的颜色和形状。\n2．愿意和同伴交流发现。"
EXPECTED_PREPARATION = "1．各种树叶若干。\n2．放大镜6个。\n3．记录纸人手一份。"
EXPECTED_WORD_PROCESS = (
    "一、观察树叶\n"
    "看一看树叶是什么颜色。\n"
    "摸一摸树叶是什么形状。\n"
    "师：你发现了什么？\n"
    "幼：叶子是绿色的。\n"
    "二、比较树叶\n"
    "把相同的树叶放在一起。\n"
    "师：这两片叶子哪里一样？\n"
    "幼：它们都是长长的。"
)
EXPECTED_TEXTBOOK_PROCESS = (
    "一、观察树叶\n"
    "●看一看树叶是什么颜色。\n"
    "●摸一摸树叶是什么形状。\n"
    "师：你发现了什么？\n"
    "幼：叶子是绿色的。\n"
    "二、比较树叶\n"
    "●把相同的树叶放在一起。\n"
    "师：这两片叶子哪里一样？\n"
    "幼：它们都是长长的。"
)


class ExpandedWordSourceTests(unittest.TestCase):
    def test_short_title_fields_materials_and_suggestion_boundary(self):
        fields = extract_labeled_split_fields(WORD_PRIVATE)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["theme"], "拾叶")
        self.assertEqual(fields["objectives"], EXPECTED_OBJECTIVES)
        self.assertEqual(fields["preparation"], EXPECTED_PREPARATION)
        self.assertEqual(fields["key_points"], "")
        self.assertEqual(fields["difficult_points"], "")
        self.assertFalse(raw_has_explicit_key_difficult(WORD_PRIVATE))
        for field in ("objectives", "preparation", "process"):
            self.assertNotIn("中班", fields[field])
            self.assertNotIn("科学", fields[field])
        process = fields["process"]
        for line in (
            "观察树叶",
            "看一看树叶是什么颜色。",
            "摸一摸树叶是什么形状。",
            "你发现了什么？",
            "叶子是绿色的。",
            "比较树叶",
            "把相同的树叶放在一起。",
            "这两片叶子哪里一样？",
            "它们都是长长的。",
        ):
            self.assertIn(line, process)
        for tail in ("活动延伸", "附录", "拾叶", "红叶子", "片片落下", "拼画"):
            self.assertNotIn(tail, process)
        self.assertNotIn("\uf06c", process)
        self.assertNotIn("\uf0d8", process)
        self.assertLess(process.index("观察树叶"), process.index("比较树叶"))
        self.assertLess(
            process.index("看一看树叶是什么颜色。"),
            process.index("你发现了什么？"),
        )
        self.assertLess(
            process.index("你发现了什么？"),
            process.index("叶子是绿色的。"),
        )
        self.assertLess(
            process.index("叶子是绿色的。"),
            process.index("比较树叶"),
        )
        self.assertLess(
            process.index("把相同的树叶放在一起。"),
            process.index("这两片叶子哪里一样？"),
        )
        validate_split_cleanup(
            WORD_PRIVATE, [fields["objectives"], fields["preparation"]]
        )
        validate_split_cleanup(WORD_PRIVATE, [process], tolerant=True)
        validate_split_process_boundary(WORD_PRIVATE, process)

    def test_symbol_list_word_keeps_the_same_boundary(self):
        fields = extract_labeled_split_fields(WORD_SYMBOLS)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["theme"], "拾叶")
        self.assertEqual(fields["objectives"], EXPECTED_OBJECTIVES)
        self.assertEqual(fields["preparation"], EXPECTED_PREPARATION)
        process = fields["process"]
        for line in (
            "观察树叶",
            "看一看树叶是什么颜色。",
            "摸一摸树叶是什么形状。",
            "你发现了什么？",
            "叶子是绿色的。",
            "比较树叶",
        ):
            self.assertIn(line, process)
        for tail in ("活动延伸", "附录", "拾叶", "红叶子", "片片落下", "拼画"):
            self.assertNotIn(tail, process)
        validate_split_cleanup(WORD_SYMBOLS, [process], tolerant=True)
        validate_split_process_boundary(WORD_SYMBOLS, process)

    # The source already has Chinese level-one numbers; the Word formatter
    # must not add a second number and must keep one 师/幼 label per speech.
    def test_private_use_word_process_is_source_preserving(self):
        fields = extract_labeled_split_fields(WORD_PRIVATE)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["process"], EXPECTED_WORD_PROCESS)

    # The same one-label rule applies when the stage bullet is an ordinary
    # list symbol rather than a Word private-use glyph.
    def test_symbol_list_word_labels_are_source_preserving(self):
        fields = extract_labeled_split_fields(WORD_SYMBOLS)
        self.assertIsNotNone(fields)
        process = fields["process"]
        self.assertNotIn("师：教师：", process)
        self.assertNotIn("师：幼儿：", process)
        for line in (
            "师：你发现了什么？",
            "幼：叶子是绿色的。",
            "师：这两片叶子哪里一样？",
            "幼：它们都是长长的。",
        ):
            self.assertIn("\n" + line, "\n" + process)


class ExpandedWordPreparationTests(unittest.TestCase):
    def test_paper_teaching_material_line_stays_in_preparation(self):
        fields = extract_labeled_split_fields(MIN_WORD)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["preparation"], MIN_PREP)
        self.assertIn("课件准备：圆盘照片。", fields["preparation"])
        self.assertIn("纸面教具：圆形卡片8张。", fields["preparation"])
        validate_split_cleanup(MIN_WORD, [fields["preparation"]])

    def test_material_preparation_control_line_stays_in_preparation(self):
        fields = extract_labeled_split_fields(MIN_WORD_MATERIAL)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["preparation"], MIN_PREP_MATERIAL)

    def test_inline_parenthetical_materials_stay_in_preparation(self):
        fields = extract_labeled_split_fields(MIN_WORD_INLINE)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["preparation"], MIN_PREP_INLINE)

    def test_uncolonned_parenthetical_materials_stay_in_preparation(self):
        fields = extract_labeled_split_fields(MIN_WORD_NO_COLON)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["preparation"], MIN_PREP_NO_COLON)

    def test_colonned_parenthetical_materials_stay_in_preparation(self):
        fields = extract_labeled_split_fields(MIN_WORD_PARENS)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["preparation"], MIN_PREP_PARENS)
        validate_split_cleanup(MIN_WORD_PARENS, [fields["preparation"]])


class ExpandedWordTypoBaselineTests(unittest.TestCase):
    def test_repeated_obvious_typo_corrections_remain_usable(self):
        fields = extract_labeled_split_fields(WORD_TYPO)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["process"].count("幼几"), 12)
        corrected = fields["process"].replace("幼几", "幼儿")
        self.assertNotIn("幼几", corrected)
        validate_split_cleanup(WORD_TYPO, [corrected], tolerant=True)

    def test_unsupported_full_sentence_still_rejected(self):
        fields = extract_labeled_split_fields(WORD_TYPO)
        self.assertIsNotNone(fields)
        corrected = fields["process"].replace("幼几", "幼儿")
        fabricated = (
            corrected
            + "\n师：请小朋友把叶子放进烤箱里烤一烤。"
            + "\n幼：好呀，我来烤。"
        )
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(WORD_TYPO, [fabricated], tolerant=True)


class ExpandedTextbookSourceTests(unittest.TestCase):
    def test_basic_activity_without_points_keeps_order_speech_and_boundary(self):
        fields = extract_labeled_split_fields(TEXTBOOK_BASIC)
        self.assertIsNotNone(fields)
        self.assertEqual(fields["theme"], "拾叶")
        self.assertEqual(fields["objectives"], EXPECTED_OBJECTIVES)
        self.assertEqual(fields["preparation"], EXPECTED_PREPARATION)
        self.assertEqual(fields["key_points"], "")
        self.assertEqual(fields["difficult_points"], "")
        self.assertFalse(raw_has_explicit_key_difficult(TEXTBOOK_BASIC))
        self.assertEqual(fields["process"], EXPECTED_TEXTBOOK_PROCESS)
        for tail in (
            "建议",
            "活动延伸",
            "附歌曲",
            "附录",
            "拾叶",
            "红叶子",
            "片片落下",
            "拼画",
        ):
            self.assertNotIn(tail, fields["process"])
        validate_split_cleanup(
            TEXTBOOK_BASIC, [fields["objectives"], fields["preparation"]]
        )
        validate_split_cleanup(
            TEXTBOOK_BASIC, [fields["process"]], tolerant=True
        )
        validate_split_process_boundary(TEXTBOOK_BASIC, fields["process"])

    def test_inline_attachment_keeps_last_sentence_and_drops_schedule(self):
        fields = extract_labeled_split_fields(INLINE_ATTACH)
        self.assertIsNotNone(fields)
        process = fields["process"]
        self.assertIn("师：请小朋友收好材料。", process)
        self.assertTrue(process.endswith("师：请小朋友收好材料。"))
        for tail in ("附：", "家长日程", "小篮子", "捡树叶", "请家长"):
            self.assertNotIn(tail, process)
        validate_split_process_boundary(INLINE_ATTACH, process)

    def test_two_distinct_process_sections_reject_mixed_but_allow_first(self):
        first = extract_labeled_split_fields(TWO_PROCESS_FIRST)
        self.assertIsNotNone(first)
        self.assertIn("观察", first["process"])
        self.assertIn("整理", first["process"])
        self.assertNotIn("比较", first["process"])
        self.assertNotIn("分类", first["process"])
        self.assertIsNone(extract_labeled_split_fields(TWO_PROCESS_MIXED))
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                TWO_PROCESS_MIXED,
                [first["objectives"], first["preparation"], first["process"]],
            )

    # The literal L title must preserve the same objectives, preparation,
    # steps and speech as the numbered layout.
    def test_letter_l_activity_title_is_recognized(self):
        fields = extract_labeled_split_fields(TEXTBOOK_L)
        self.assertIsNotNone(fields, "基本活动L 标题未被识别")
        self.assertEqual(fields["theme"], "拾叶")
        self.assertEqual(fields["objectives"], EXPECTED_OBJECTIVES)
        self.assertEqual(fields["preparation"], EXPECTED_PREPARATION)
        self.assertEqual(fields["process"], EXPECTED_TEXTBOOK_PROCESS)

    # 开学活动 is an expanded source label with the same fields as the
    # numbered layout.
    def test_opening_activity_title_is_recognized(self):
        fields = extract_labeled_split_fields(TEXTBOOK_OPEN)
        self.assertIsNotNone(fields, "开学活动 标题未被识别")
        self.assertEqual(fields["theme"], "拾叶")
        self.assertEqual(fields["objectives"], EXPECTED_OBJECTIVES)
        self.assertEqual(fields["preparation"], EXPECTED_PREPARATION)
        self.assertEqual(fields["process"], EXPECTED_TEXTBOOK_PROCESS)


class ExpandedSourceRejectionTests(unittest.TestCase):
    def test_two_textbook_lessons_are_rejected_with_first_lesson_fields(self):
        first = extract_labeled_split_fields(TEXTBOOK_BASIC)
        self.assertIsNotNone(first)
        self.assertIsNone(extract_labeled_split_fields(TEXTBOOK_TWO))
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                TEXTBOOK_TWO,
                [first["objectives"], first["preparation"], first["process"]],
            )

    def test_two_word_lessons_are_rejected_with_first_lesson_fields(self):
        first = extract_labeled_split_fields(WORD_PRIVATE)
        self.assertIsNotNone(first)
        self.assertIsNone(extract_labeled_split_fields(WORD_TWO))
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                WORD_TWO,
                [first["objectives"], first["preparation"]],
            )
            validate_split_cleanup(
                WORD_TWO, [first["process"]], tolerant=True
            )
            validate_split_process_boundary(WORD_TWO, first["process"])

    def test_fabricated_word_process_is_rejected(self):
        fields = extract_labeled_split_fields(WORD_PRIVATE)
        self.assertIsNotNone(fields)
        fabricated = (
            fields["process"]
            + "\n师：请小朋友把树叶放进烤箱里烤一烤。"
            + "\n幼：好呀，我来烤。"
        )
        with self.assertRaises(DailyProcessContractError):
            validate_split_cleanup(
                WORD_PRIVATE, [fabricated], tolerant=True
            )
