"""Structure-only tests for the I5 docx generator (slice 2).

No MySQL, no HTTP, no LibreOffice, no browser. Fixtures reuse the real
``word_export_mapping`` view models; the only test helpers added here are for
OOXML structure inspection, never a second copy of the business mapping.
"""

import hashlib
import io
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from lxml import etree

from app.services import word_export_docx as docx
from app.services import word_export_mapping as mapping


W = docx.W


# ---------------------------------------------------------------------------
# OOXML inspection helpers (structure only)
# ---------------------------------------------------------------------------


def _open(data):
    self_ok = zipfile.is_zipfile(io.BytesIO(data))
    assert self_ok
    archive = zipfile.ZipFile(io.BytesIO(data))
    root = etree.fromstring(archive.read("word/document.xml"))
    return archive, root


def _text(root):
    return "".join(t.text or "" for t in root.iter(docx._w("t")))


def _tables(root):
    return root.findall(f".//{docx._w('tbl')}")


def _page_breaks(root):
    return root.findall(f".//{docx._w('br')}[@{docx._w('type')}='page']")


def _red_text(root):
    parts = []
    for run in root.iter(docx._w("r")):
        color = run.find(f"{docx._w('rPr')}/{docx._w('color')}")
        if color is not None and color.get(docx._w("val")) == "FF0000":
            parts.append("".join(t.text or "" for t in run.iter(docx._w("t"))))
    return "".join(parts)


def _grid_spans(row):
    spans = []
    for cell in row.findall(docx._w("tc")):
        grid_span = cell.find(f"{docx._w('tcPr')}/{docx._w('gridSpan')}")
        spans.append(int(grid_span.get(docx._w("val"))) if grid_span is not None else 1)
    return spans


def _style_pprs(styles, style_id):
    """Paragraph-property chain for a style, base style first."""
    chain = []
    seen = set()
    while style_id and style_id not in seen:
        seen.add(style_id)
        style = next(
            (
                candidate
                for candidate in styles.findall(docx._w("style"))
                if candidate.get(docx._w("styleId")) == style_id
            ),
            None,
        )
        if style is None:
            break
        chain.append(style.find(docx._w("pPr")))
        based_on = style.find(docx._w("basedOn"))
        style_id = based_on.get(docx._w("val")) if based_on is not None else None
    return list(reversed(chain))


def _effective_indent(styles, paragraph):
    """Merge ``w:ind`` from the applied styles and direct paragraph format."""
    sources = []
    p_pr = paragraph.find(docx._w("pPr"))
    if p_pr is not None:
        p_style = p_pr.find(docx._w("pStyle"))
        if p_style is not None:
            sources.extend(_style_pprs(styles, p_style.get(docx._w("val"))))
        sources.append(p_pr)
    indent = {}
    for source in sources:
        if source is None:
            continue
        node = source.find(docx._w("ind"))
        if node is not None:
            indent.update(
                {etree.QName(key).localname: value for key, value in node.attrib.items()}
            )
    return indent


def _assert_no_strikethrough(test, root):
    for tag in ("strike", "dstrike"):
        for element in root.iter(docx._w(tag)):
            value = element.get(docx._w("val"))
            test.assertIn(value, (None, "false", "0"))


def _body_blocks(root):
    """Text of each complete plan block (title + subtitle + table).

    Blocks are split on inter-plan page breaks; ``sectPr`` and the page-break
    paragraph itself carry no business text. A single-plan document therefore
    has one block, and the Nth plan of a merged export is ``blocks[N-1]``.
    """
    body = root.find(docx._w("body"))
    blocks = [[]]
    for child in body:
        if child.tag == docx._w("sectPr"):
            continue
        if child.tag == docx._w("p") and child.find(
            f".//{docx._w('br')}[@{docx._w('type')}='page']"
        ) is not None:
            blocks.append([])
            continue
        blocks[-1].append(_text(child))
    return ["\n".join(block) for block in blocks]


def _block_header_paragraphs(root):
    """Header paragraphs (title, subtitle) of every plan block, in order.

    A header paragraph list ends when the block's table starts; the inter-plan
    page-break paragraph carries no text and is skipped.
    """
    body = root.find(docx._w("body"))
    blocks = []
    current = []
    for child in body:
        if child.tag == docx._w("sectPr"):
            continue
        if child.tag == docx._w("tbl"):
            blocks.append(current)
            current = []
        elif child.tag == docx._w("p") and child.find(
            f".//{docx._w('br')}[@{docx._w('type')}='page']"
        ) is None:
            current.append(child)
    return blocks


def _paragraph_jc(paragraph):
    jc = paragraph.find(f"{docx._w('pPr')}/{docx._w('jc')}")
    return jc.get(docx._w("val")) if jc is not None else None


def _run_bold_value(run, tag="b"):
    """Explicit ``w:b``/``w:bCs`` value; None when missing or val-less."""
    element = run.find(f"{docx._w('rPr')}/{docx._w(tag)}")
    if element is None:
        return None
    return element.get(docx._w("val"))


# ---------------------------------------------------------------------------
# fixtures (reuse the mapping layer)
# ---------------------------------------------------------------------------


def _daily_content(**overrides):
    content = {
        "morning_games": [
            {
                "group_id": "g1",
                "group_kind": "collective",
                "games": [{"game_id": "x1", "name": "跳圈圈"}],
                "focus_guidance": "重点A",
                "shared_objectives": "目标A",
                "guidance_points": "要点A",
            },
            {
                "group_id": "g2",
                "group_kind": "free_choice",
                "games": [{"game_id": "x2", "name": "滚球"}],
                "focus_guidance": "重点B",
                "shared_objectives": "目标B",
                "guidance_points": "要点B",
            },
        ],
        "morning_talk": {"topic": "话题", "questions": "问题设计"},
        "group_activity": {
            "theme": "活动主题",
            "objectives": "活动目标文本",
            "preparation": "活动准备文本",
            "key_points": "活动重点文本",
            "difficult_points": "活动难点文本",
            "process": "第一步。\n第二步。",
        },
        "post_group_games": [
            {
                "group_id": "g3",
                "context_kind": "area",
                "area": "建构区",
                "games": [{"game_id": "x3", "name": "搭城堡"}],
                "focus_guidance": "区域重点",
                "objectives": "区域目标",
                "guidance": "区域指导",
                "support_strategy": "区域支持",
            }
        ],
        "afternoon_outdoor": {
            "group_id": "g4",
            "area": "操场",
            "games": [{"game_id": "x4", "name": "跑步"}],
            "observation_focus": "户外观察",
            "objectives": "户外目标",
            "guidance": "户外指导",
            "support_strategy": "户外支持",
        },
        "reflection": "一日反思文本",
    }
    content.update(overrides)
    return content


def _daily_record(**kw):
    defaults = dict(
        plan_id="dp1",
        class_id="cls1",
        term_id="ter1",
        plan_date=date(2026, 9, 1),
        week_number=1,
        weekday=2,
        creator_id="tch1",
        creator_display_name="甲老师",
        school_name="阳光园",
        class_name="中一",
        grade="中班",
        content_id="c1",
        content_version=1,
        adopted_content=_daily_content(),
        split_baseline=None,
        warnings=(),
    )
    defaults.update(kw)
    return SimpleNamespace(**defaults)


def _daily_view(**kw):
    return mapping.map_daily_plan(_daily_record(**kw))


def _weekly_content(
    *,
    theme="我是中班小朋友",
    det=None,
    slots=None,
    focus=None,
    columns=None,
    materials="纸杯、托盘",
):
    content = {
        "theme": theme,
        "deterministic": det or [],
        "outdoor_game_slots": {
            "collective_1": {
                "source_kind": "manual",
                "name": "老狼",
                "shared_objectives": "目标1",
                "guidance_points": "指导1",
                "focus_guidance": "重点1",
            },
            "collective_2": None,
            "free_choice_1": {
                "source_kind": "manual",
                "name": "圈圈乐",
                "shared_objectives": "目标2",
                "guidance_points": "",
                "focus_guidance": "",
            },
        },
        "focus_area": focus
        if focus is not None
        else {
            "source_kind": "daily_plan",
            "context_kind": "area",
            "area": "攀爬区",
            "name": "攀爬",
            "objectives": "区域目标",
            "guidance": "区域指导",
            "support_strategy": "区域支持",
        },
        "weekly_columns": {
            "key_week_focus": "本周重点内容",
            "environment_setup": "环境创设内容",
            "habit_culture": "生活习惯内容",
            "home_cooperation": "家园共育内容",
        },
        "materials": materials,
    }
    if slots:
        content["outdoor_game_slots"].update(slots)
    if columns:
        content["weekly_columns"].update(columns)
    return content


def _det(day, *, day_state="teaching", plan_state="saved", effective=None):
    return {
        "date": day.isoformat(),
        "day_state": day_state,
        "plan_state": plan_state,
        "source": {},
        "override": {},
        "effective": effective or {},
    }


def _weekly_item(**kw):
    defaults = dict(
        plan_id="wp1",
        term_id="ter1",
        week_number=1,
        confirmed_version=1,
        content=_weekly_content(),
        warnings=(),
        term_start=date(2026, 9, 1),
        term_end=date(2026, 9, 30),
        week_days={
            date(2026, 9, 1): "teaching",
            date(2026, 9, 2): "teaching",
            date(2026, 9, 3): "teaching",
            date(2026, 9, 4): "teaching",
            date(2026, 9, 5): "rest",
            date(2026, 9, 6): "rest",
        },
        school_name="阳光园",
        class_name="中一",
        grade="中班",
        header_teacher_names=["甲老师", "乙老师"],
        caregiver_name="丙老师",
    )
    defaults.update(kw)
    return SimpleNamespace(**defaults)


def _weekly_view(**kw):
    return mapping.map_weekly_plan(_weekly_item(**kw))


# ---------------------------------------------------------------------------
# controlled template baseline
# ---------------------------------------------------------------------------


class TemplateAssetTests(unittest.TestCase):
    def test_daily_template_registry_and_structure(self):
        digest = hashlib.sha256(docx.DAILY_TEMPLATE.read_bytes()).hexdigest()
        self.assertEqual(digest, docx.DAILY_TEMPLATE_SHA256)
        with zipfile.ZipFile(docx.DAILY_TEMPLATE) as archive:
            self.assertIn("word/document.xml", archive.namelist())
            root = etree.fromstring(archive.read("word/document.xml"))
        # 5 physical tables, canonical single-day block with 19 rows.
        tables = _tables(root)
        self.assertEqual(len(tables), 5)
        self.assertEqual(len(tables[0].findall(docx._w("tr"))), 19)
        text = _text(root)
        for label in ("晨间活动：", "晨间谈话：", "集体活动：", "室内区域游戏：", "一日活动反思："):
            self.assertIn(label, text)

    def test_weekly_template_registry_and_structure(self):
        digest = hashlib.sha256(docx.WEEKLY_TEMPLATE.read_bytes()).hexdigest()
        self.assertEqual(digest, docx.WEEKLY_TEMPLATE_SHA256)
        with zipfile.ZipFile(docx.WEEKLY_TEMPLATE) as archive:
            names = archive.namelist()
            self.assertIn("word/document.xml", names)
            self.assertIn("word/numbering.xml", names)
            root = etree.fromstring(archive.read("word/document.xml"))
        tables = _tables(root)
        self.assertEqual(len(tables), 5)
        first = tables[0]
        rows = first.findall(docx._w("tr"))
        self.assertEqual(len(rows), 9)
        # Header row: 2 label cells + 5 weekday columns; merged content rows.
        self.assertEqual(len(_grid_spans(rows[0])), 7)
        self.assertEqual(_grid_spans(rows[3]), [1, 1, 5])
        self.assertEqual(_grid_spans(rows[5]), [1, 6])
        text = _text(root)
        for label in ("本周重点", "环境创设", "生活习惯培养", "家园共育", "户外游戏", "区域游戏"):
            self.assertIn(label, text)

    def test_missing_template_raises(self):
        with self.assertRaises(docx.WordTemplateError):
            docx.generate_daily_export_docx(
                [_daily_view()], template_path=Path("/tmp/opencode/no-such-template.docx")
            )

    def test_hash_mismatch_raises(self):
        with self.assertRaises(docx.WordTemplateError):
            docx._read_template_bytes(str(docx.DAILY_TEMPLATE), "0" * 64)

    def test_non_zip_asset_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.docx"
            bad.write_bytes(b"not a zip")
            with self.assertRaises(docx.WordTemplateError):
                docx.generate_daily_export_docx([_daily_view()], template_path=bad)


# ---------------------------------------------------------------------------
# daily plan
# ---------------------------------------------------------------------------


class DailyDocxTests(unittest.TestCase):
    def test_w1_single_complete_structure_and_content(self):
        data = docx.generate_daily_export_docx([_daily_view()])
        _, root = _open(data)
        self.assertEqual(len(_tables(root)), 1)
        self.assertEqual(len(_page_breaks(root)), 0)
        text = _text(root)
        for expected in (
            "阳光园一日活动计划",
            "中一",
            "甲老师",
            "第 1 周",
            "9 月 1 日  周二",
            "体能大循环：",
            "集体游戏：跳圈圈",
            "自主游戏：滚球",
            "重点A",
            "目标B",
            "话题：话题",
            "问题设计：问题设计",
            "活动主题：活动主题",
            "活动准备文本",
            "活动难点文本",
            "第一步。",
            "第二步。",
            "建构区",
            "搭城堡",
            "区域支持",
            "操场",
            "户外观察",
            "户外支持",
            "一日反思文本",
        ):
            self.assertIn(expected, text, expected)
        # R18-B: the signature uses only the class and creator snapshots.
        header = _block_header_paragraphs(root)[0]
        self.assertEqual(_text(header[1]), "中一 甲老师")
        self.assertNotIn("中班", text)
        # No template sample people / sample text survives.
        for residue in ("SYNTHETIC-SCHOOL-RESIDUE", "SYNTHETIC-TEACHER-RESIDUE", "暑假趣事多", "蜜雪冰城"):
            self.assertNotIn(residue, text, residue)

    def test_w1_empty_content_keeps_columns_without_sample(self):
        data = docx.generate_daily_export_docx([_daily_view(adopted_content={})])
        _, root = _open(data)
        text = _text(root)
        for label in (
            "晨间活动：",
            "晨间谈话：",
            "集体活动：",
            "室内区域游戏：",
            "下午：",
            "一日活动反思：",
            "体能大循环：",
            "重点指导：",
            "指导要点：",
            "支持策略：",
        ):
            self.assertIn(label, text, label)
        for residue in ("跳圈圈", "蜜雪冰城", "暑假趣事多", "SYNTHETIC-TEACHER-RESIDUE", "SYNTHETIC-SCHOOL-RESIDUE"):
            self.assertNotIn(residue, text, residue)

    def test_w1_reflection_label_once_with_body(self):
        data = docx.generate_daily_export_docx([_daily_view()])
        _, root = _open(data)
        table = _tables(root)[0]
        # The template's left-cell label is the only occurrence.
        self.assertEqual(_text(table).count("一日活动反思："), 1)
        reflection_row = _reflection_row(table)
        self.assertEqual(len(reflection_row), 1)
        self.assertEqual(_cells_text(reflection_row[0], 1), "一日反思文本")

    def test_w1_reflection_label_once_when_empty(self):
        data = docx.generate_daily_export_docx([_daily_view(adopted_content={})])
        _, root = _open(data)
        table = _tables(root)[0]
        self.assertEqual(_text(table).count("一日活动反思："), 1)
        reflection_row = _reflection_row(table)
        self.assertEqual(len(reflection_row), 1)
        # Empty stays empty: no repeated label, no template sample backfill.
        self.assertEqual(_cells_text(reflection_row[0], 1), "")

    def test_w2_redline_insert_replace_delete(self):
        baseline = "准备纸杯。\n观察变化。\n删除我。"
        final = "准备纸杯。\n缓慢变化。\n新增提醒：先检查纸杯边缘，再开始探索。"
        view = _daily_view(
            adopted_content=_daily_content(
                group_activity={
                    "theme": "主题",
                    "process": final,
                }
            ),
            split_baseline={"group_activity_process": baseline},
        )
        data = docx.generate_daily_export_docx([view])
        _, root = _open(data)
        red = _red_text(root)
        self.assertIn("缓", red)
        self.assertIn("新增提醒：先检查纸杯边缘，再开始探索", red)
        self.assertNotIn("准备纸杯。", red)
        self.assertIn("准备纸杯。", _text(root))
        self.assertNotIn("删除我", _text(root))
        _assert_no_strikethrough(self, root)

    def test_w2_no_baseline_has_no_red(self):
        view = _daily_view(
            adopted_content=_daily_content(
                group_activity={"theme": "主题", "process": "无基准最终过程"}
            ),
            split_baseline=None,
        )
        data = docx.generate_daily_export_docx([view])
        _, root = _open(data)
        self.assertEqual(_red_text(root), "")
        self.assertIn("无基准最终过程", _text(root))

    def test_w3_multi_day_order_and_page_breaks(self):
        views = [
            _daily_view(plan_id="a", plan_date=date(2026, 9, 4), weekday=5),
            _daily_view(plan_id="b", plan_date=date(2026, 9, 1), weekday=2),
            _daily_view(plan_id="c", plan_date=date(2026, 9, 2), weekday=3),
        ]
        data = docx.generate_daily_export_docx(views)
        _, root = _open(data)
        tables = _tables(root)
        self.assertEqual(len(tables), 3)
        self.assertEqual(len(_page_breaks(root)), 2)
        order = [_text(table).split("第")[1].split("周")[0].strip() for table in tables]
        self.assertEqual(order, ["1", "1", "1"])
        dates = [_text(table) for table in tables]
        self.assertIn("9 月 4 日", dates[0])
        self.assertIn("9 月 1 日", dates[1])
        self.assertIn("9 月 2 日", dates[2])

    def test_w3_single_and_merged_same_content(self):
        view = _daily_view()
        single = docx.generate_daily_export_docx([view])
        _, single_root = _open(single)
        merged = docx.generate_daily_export_docx(
            [
                _daily_view(plan_id="z", plan_date=date(2026, 9, 2), weekday=3),
                view,
            ]
        )
        _, merged_root = _open(merged)
        merged_tables = _tables(merged_root)
        self.assertEqual(len(merged_tables), 2)
        # The whole plan block (its own title + subtitle + table) must be
        # identical, not only the table body.
        single_blocks = _body_blocks(single_root)
        merged_blocks = _body_blocks(merged_root)
        self.assertEqual(len(single_blocks), 1)
        self.assertEqual(len(merged_blocks), 2)
        self.assertEqual(single_blocks[0], merged_blocks[1])

    def test_w3_multi_day_each_plan_keeps_own_header(self):
        first = _daily_view(
            plan_id="a",
            plan_date=date(2026, 9, 1),
            weekday=2,
            school_name="甲园",
            grade="小班",
            class_name="小一",
            creator_display_name="甲老师",
        )
        second = _daily_view(
            plan_id="b",
            plan_date=date(2026, 9, 2),
            weekday=3,
            school_name="乙园",
            grade="大班",
            class_name="大三",
            creator_display_name="乙老师",
        )
        data = docx.generate_daily_export_docx([first, second])
        _, root = _open(data)
        text = _text(root)
        # Both headers survive exactly once, in input order. R18-B: the
        # signature shows class + creator only, no grade part.
        self.assertEqual(text.count("甲园一日活动计划"), 1)
        self.assertEqual(text.count("乙园一日活动计划"), 1)
        self.assertEqual(text.count("小一 甲老师"), 1)
        self.assertEqual(text.count("大三 乙老师"), 1)
        self.assertNotIn("小班", text)
        self.assertNotIn("大班", text)
        self.assertLess(
            text.index("甲园一日活动计划"), text.index("乙园一日活动计划")
        )
        # Exactly one inter-plan page break, none before the first plan.
        self.assertEqual(len(_page_breaks(root)), 1)
        blocks = _body_blocks(root)
        self.assertEqual(len(blocks), 2)
        self.assertIn("甲园一日活动计划", blocks[0])
        self.assertIn("小一 甲老师", blocks[0])
        self.assertNotIn("乙园", blocks[0])
        # Second plan is not represented by the first plan's header.
        self.assertIn("乙园一日活动计划", blocks[1])
        self.assertIn("大三 乙老师", blocks[1])
        self.assertNotIn("甲园", blocks[1])
        self.assertNotIn("小一", blocks[1])
        # Each table keeps its own date.
        tables = _tables(root)
        self.assertEqual(len(tables), 2)
        self.assertIn("9 月 1 日  周二", _text(tables[0]))
        self.assertIn("9 月 2 日  周三", _text(tables[1]))

    def test_same_kind_post_groups_keep_both_blocks(self):
        content = _daily_content()
        second = dict(content["post_group_games"][0])
        second["context_kind"] = "special_room"
        second["area"] = "美工室"
        content["post_group_games"] = [content["post_group_games"][0], second]
        data = docx.generate_daily_export_docx([_daily_view(adopted_content=content)])
        _, root = _open(data)
        text = _text(root)
        self.assertIn("室内区域游戏：", text)
        self.assertIn("专用室游戏：", text)
        self.assertIn("美工室", text)

    def test_daily_header_replaces_school_and_no_sample_term_range(self):
        data = docx.generate_daily_export_docx([_daily_view(school_name="示范园")])
        _, root = _open(data)
        text = _text(root)
        self.assertIn("示范园一日活动计划", text)
        self.assertNotIn("2026.9-2027.1", text)

    def test_output_zip_preserves_other_members_and_template_hash(self):
        data = docx.generate_daily_export_docx([_daily_view()])
        with zipfile.ZipFile(io.BytesIO(data)) as out:
            with zipfile.ZipFile(docx.DAILY_TEMPLATE) as source:
                self.assertEqual(
                    sorted(out.namelist()), sorted(source.namelist())
                )
                for info in source.infolist():
                    if info.filename != "word/document.xml":
                        self.assertEqual(out.read(info.filename), source.read(info.filename))
        self.assertEqual(
            hashlib.sha256(docx.DAILY_TEMPLATE.read_bytes()).hexdigest(),
            docx.DAILY_TEMPLATE_SHA256,
        )


# ---------------------------------------------------------------------------
# grade display at the Word boundary (I2 enum -> Chinese header label)
# ---------------------------------------------------------------------------


class GradeHeaderDocxTests(unittest.TestCase):
    """Grade display rules at the Word boundary after the 2026-10-17 R18
    decision: the daily signature shows only the class + creator snapshots
    (grade stays in the data model/mapping), while the weekly class line still
    renders 小班/中班/大班 for the real persisted enum values."""

    _ENUM = (("small", "小班"), ("middle", "中班"), ("large", "大班"))

    def test_r18b_daily_subtitle_omits_grade_for_each_enum_value(self):
        for code, label in self._ENUM:
            data = docx.generate_daily_export_docx(
                [_daily_view(grade=code, class_name="中一")]
            )
            _, root = _open(data)
            text = _text(root)
            self.assertIn("中一 甲老师", text, code)
            self.assertNotIn(f"{label} 中一", text, code)
            self.assertNotIn(label, text, code)
            self.assertNotIn(code, text, code)

    def test_w6_weekly_class_line_shows_chinese_for_each_enum_value(self):
        for code, label in self._ENUM:
            data = docx.generate_weekly_export_docx(
                [_weekly_view(grade=code, class_name="中一")]
            )
            _, root = _open(data)
            self.assertIn(f"班级：{label} 中一", _text(root), code)
            self.assertNotIn(f"班级：{code} 中一", _text(root), code)

    def test_r18b_daily_fixture_drops_grade_weekly_keeps_it(self):
        # Legacy Chinese fixtures: the daily signature keeps class + teacher
        # only; the weekly class line keeps the grade label unchanged.
        data = docx.generate_daily_export_docx([_daily_view()])
        _, root = _open(data)
        self.assertIn("中一 甲老师", _text(root))
        self.assertNotIn("中班", _text(root))
        weekly = docx.generate_weekly_export_docx(
            [_weekly_view(grade="大班", class_name="向日葵班")]
        )
        _, weekly_root = _open(weekly)
        self.assertIn("班级：大班 向日葵班", _text(weekly_root))

    def test_r18b_daily_empty_grade_same_signature_no_double_space(self):
        data = docx.generate_daily_export_docx(
            [_daily_view(grade="", class_name="中一")]
        )
        _, root = _open(data)
        header = _block_header_paragraphs(root)[0]
        self.assertEqual(_text(header[1]), "中一 甲老师")
        self.assertNotIn("  中一", _text(root))
        self.assertNotIn("  ", _text(header[1]))

    def test_r18b_merged_daily_snapshots_class_only(self):
        first = _daily_view(
            plan_id="a",
            plan_date=date(2026, 9, 1),
            weekday=2,
            grade="small",
            class_name="小一",
            creator_display_name="甲老师",
        )
        second = _daily_view(
            plan_id="b",
            plan_date=date(2026, 9, 2),
            weekday=3,
            grade="large",
            class_name="大三",
            creator_display_name="乙老师",
        )
        data = docx.generate_daily_export_docx([first, second])
        _, root = _open(data)
        blocks = _body_blocks(root)
        self.assertEqual(len(blocks), 2)
        self.assertIn("小一 甲老师", blocks[0])
        self.assertNotIn("大三", blocks[0])
        self.assertIn("大三 乙老师", blocks[1])
        self.assertNotIn("小一", blocks[1])
        for grade_label in ("小班", "大班"):
            self.assertNotIn(grade_label, _text(root), grade_label)
        for code in ("small", "large"):
            self.assertNotIn(code, _text(root), code)

    def test_w5_merged_weekly_mixed_grades_each_plan_shows_own_grade(self):
        first = _weekly_view(plan_id="wa", week_number=1, grade="small")
        second = _weekly_view(
            plan_id="wb",
            week_number=2,
            grade="middle",
        )
        data = docx.generate_weekly_export_docx([first, second])
        _, root = _open(data)
        blocks = _body_blocks(root)
        self.assertEqual(len(blocks), 2)
        self.assertIn("班级：小班 中一", blocks[0])
        self.assertNotIn("班级：中班 中一", blocks[0])
        self.assertIn("班级：中班 中一", blocks[1])
        self.assertNotIn("班级：小班 中一", blocks[1])
        self.assertNotIn("small", _text(root))
        self.assertNotIn("middle", _text(root))

    def test_input_view_grade_not_modified_for_either_kind(self):
        daily = _daily_view(grade="large")
        docx.generate_daily_export_docx([daily])
        self.assertEqual(daily["header"]["grade"], "大班")
        weekly = _weekly_view(grade="small")
        docx.generate_weekly_export_docx([weekly])
        self.assertEqual(weekly["header"]["grade"], "小班")


# ---------------------------------------------------------------------------
# R18 daily-plan format (2026-10-17 user decision, spec §12.4)
# ---------------------------------------------------------------------------


class R18DailyFormatDocxTests(unittest.TestCase):
    """Output-level checks for the three R18 adjustments.

    A: every daily title paragraph is explicitly centered (also with an empty
    or long school snapshot), never via space padding.
    B: the signature uses the plan's class + creator snapshots, no grade part,
    and never rewrites the class text itself.
    C: every run inside the daily table carries explicit ``w:b``/``w:bCs``
    off so neither direct formatting nor inherited template/style bold can
    survive; red comparison runs stay red.
    """

    def test_r18a_title_centered_normal_empty_and_long_school(self):
        long_school = "超长园所名称用于自然换行验证" * 3
        cases = (
            ("阳光园", "阳光园一日活动计划"),
            (None, "一日活动计划"),
            ("", "一日活动计划"),
            (long_school, long_school + "一日活动计划"),
        )
        for school, expected in cases:
            data = docx.generate_daily_export_docx(
                [_daily_view(school_name=school)]
            )
            _, root = _open(data)
            blocks = _block_header_paragraphs(root)
            self.assertEqual(len(blocks), 1)
            title, subtitle = blocks[0]
            self.assertEqual(_paragraph_jc(title), "center", school)
            self.assertEqual(_text(title), expected)
            # centered by paragraph alignment, never by space simulation
            self.assertEqual(_text(title), _text(title).strip())
            self.assertNotIn("  ", _text(title))
            # the signature keeps its template alignment
            self.assertEqual(_paragraph_jc(subtitle), "center")

    def test_r18a_merged_export_centers_every_title(self):
        views = [
            _daily_view(plan_id="a", school_name="甲园"),
            _daily_view(
                plan_id="b",
                plan_date=date(2026, 9, 2),
                weekday=3,
                school_name=None,
            ),
        ]
        data = docx.generate_daily_export_docx(views)
        _, root = _open(data)
        blocks = _block_header_paragraphs(root)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(_paragraph_jc(blocks[0][0]), "center")
        self.assertEqual(_text(blocks[0][0]), "甲园一日活动计划")
        self.assertEqual(_paragraph_jc(blocks[1][0]), "center")
        self.assertEqual(_text(blocks[1][0]), "一日活动计划")

    def test_r18b_signature_snapshots_class_plus_teacher(self):
        first = _daily_view(
            plan_id="a",
            grade="middle",
            class_name="体验中四班",
            creator_display_name="体验教师",
        )
        second = _daily_view(
            plan_id="b",
            plan_date=date(2026, 9, 2),
            weekday=3,
            grade="large",
            class_name="大班一班",
            creator_display_name="乙老师",
        )
        data = docx.generate_daily_export_docx([first, second])
        _, root = _open(data)
        blocks = _block_header_paragraphs(root)
        self.assertEqual(_text(blocks[0][1]), "体验中四班 体验教师")
        # the class text itself is preserved verbatim even when it contains
        # grade characters; only the extra grade part is gone
        self.assertEqual(_text(blocks[1][1]), "大班一班 乙老师")
        self.assertNotIn("中班 体验中四班", _text(root))
        self.assertEqual(_text(root).count("大班"), 1)
        self.assertEqual(_text(root).count("体验中四班"), 1)

    def test_r18c_all_daily_table_runs_explicit_bold_off(self):
        baseline = "第一段。\n第二段。"
        final = (
            "第一段。\n新增：先检查纸杯边缘。\n第三段长内容。" + "重复。" * 40
        )
        view = _daily_view(
            adopted_content=_daily_content(
                group_activity={"theme": "主题", "process": final}
            ),
            split_baseline={"group_activity_process": baseline},
        )
        empty_view = _daily_view(plan_id="e", adopted_content={})
        data = docx.generate_daily_export_docx([view, empty_view])
        _, root = _open(data)
        tables = _tables(root)
        self.assertEqual(len(tables), 2)
        text_runs = 0
        for table in tables:
            for run in table.iter(docx._w("r")):
                self.assertIn(_run_bold_value(run, "b"), ("false", "0"))
                self.assertIn(_run_bold_value(run, "bCs"), ("false", "0"))
                if _text(run):
                    text_runs += 1
        # fixed labels + dynamic labels + long process + empty columns all run
        # through the same normalization
        self.assertGreater(text_runs, 50)
        table_text = _text(tables[0]) + _text(tables[1])
        for label in (
            "晨间活动：",
            "一日活动反思：",
            "重点指导：",
            "活动过程：",
            "第 1 周",
        ):
            self.assertIn(label, table_text)
        # non-bold must not have touched other run properties
        sized = [
            run
            for run in tables[0].iter(docx._w("r"))
            if run.find(f"{docx._w('rPr')}/{docx._w('sz')}") is not None
        ]
        self.assertTrue(sized)
        # red comparison runs keep their color and are explicitly non-bold
        red = _red_text(root)
        self.assertIn("新增：先检查纸杯边缘", red)
        red_runs = 0
        for run in tables[0].iter(docx._w("r")):
            color = run.find(f"{docx._w('rPr')}/{docx._w('color')}")
            if color is not None and color.get(docx._w("val")) == "FF0000":
                red_runs += 1
                self.assertIn(_run_bold_value(run, "b"), ("false", "0"))
        self.assertGreater(red_runs, 0)

    def test_r18c_no_baseline_export_has_no_red(self):
        data = docx.generate_daily_export_docx(
            [_daily_view(split_baseline=None)]
        )
        _, root = _open(data)
        self.assertEqual(_red_text(root), "")
        for run in _tables(root)[0].iter(docx._w("r")):
            self.assertIn(_run_bold_value(run, "b"), ("false", "0"))

    def test_r18_daily_normalization_not_applied_to_weekly_output(self):
        data = docx.generate_weekly_export_docx([_weekly_view()])
        _, root = _open(data)
        for run in root.iter(docx._w("r")):
            self.assertNotIn(_run_bold_value(run, "b"), ("false", "0"))
            self.assertNotIn(_run_bold_value(run, "bCs"), ("false", "0"))


# ---------------------------------------------------------------------------
# weekly plan
# ---------------------------------------------------------------------------


class WeeklyDocxTests(unittest.TestCase):
    def test_w4_weekly_outdoor_and_focus_keep_only_confirmed_labels(self):
        content = _weekly_content()
        data = docx.generate_weekly_export_docx([_weekly_view(content=content)])
        _, root = _open(data)
        text = _text(root)
        self.assertIn("集体游戏：1.《老狼》（目标：目标1）", text)
        self.assertIn("自主游戏：《圈圈乐》（目标：目标2）", text)
        self.assertNotIn("指导1", text)
        self.assertNotIn("重点1", text)
        self.assertNotIn("指导要点：", text)
        self.assertIn("本周重点指导区域：攀爬区", text)
        self.assertIn("目标：区域目标", text)
        self.assertIn("材料：纸杯、托盘", text)
        self.assertIn("指导：区域指导", text)
        self.assertNotIn("区域支持", text)
        self.assertNotIn("支持策略：", text)

    def test_w4_five_columns_holiday_and_missing_plan(self):
        week_days = {
            date(2026, 8, 31): "teaching",
            date(2026, 9, 1): "teaching",
            date(2026, 9, 2): "rest",
            date(2026, 9, 3): "teaching",
            date(2026, 9, 4): "teaching",
        }
        content = _weekly_content(
            theme="主题A",
            det=[
                _det(
                    date(2026, 9, 1),
                    effective={
                        "morning_talk_topic": "谈话一",
                        "group_activity_theme": "活动一",
                    },
                ),
                # no_plan + empty effective -> empty, never labelled holiday.
                _det(
                    date(2026, 9, 3),
                    plan_state="no_plan",
                    effective={
                        "morning_talk_topic": "",
                        "group_activity_theme": "",
                    },
                ),
            ],
        )
        view = _weekly_view(
            week_days=week_days,
            term_start=date(2026, 8, 31),
            term_end=date(2026, 9, 30),
            content=content,
        )
        data = docx.generate_weekly_export_docx([view])
        _, root = _open(data)
        table = _tables(root)[0]
        rows = table.findall(docx._w("tr"))
        self.assertEqual(len(_grid_spans(rows[0])), 7)  # 2 labels + 5 columns
        self.assertEqual(_grid_spans(rows[3]), [1, 1, 5])
        text = _text(table)
        self.assertIn("谈话一", text)
        self.assertIn("活动一", text)
        self.assertIn(docx._HOLIDAY_MARKER, text)
        # The missing-plan teaching day is empty, not a holiday.
        self.assertNotIn("假期", _cells_text(rows[1], 5))
        # Header range = first..last teaching day.
        self.assertIn("2026 年 8 月31日——9月4日", _text(root))

    def test_w4_six_and_seven_teaching_day_columns(self):
        for week_days, expected in (
            (
                {
                    date(2026, 8, 31): "teaching",
                    date(2026, 9, 1): "teaching",
                    date(2026, 9, 5): "teaching",
                },
                6,
            ),
            (
                {
                    date(2026, 9, 5): "teaching",
                    date(2026, 9, 6): "teaching",
                },
                7,
            ),
        ):
            view = _weekly_view(
                week_days=week_days,
                term_start=date(2026, 8, 31),
                term_end=date(2026, 10, 30),
            )
            self.assertEqual(len(view["columns"]), expected)
            data = docx.generate_weekly_export_docx([view])
            _, root = _open(data)
            grid = root.find(f".//{docx._w('tblGrid')}")
            self.assertEqual(len(grid.findall(docx._w("gridCol"))), expected + 2)
            for row in _tables(root)[0].findall(docx._w("tr")):
                self.assertEqual(sum(_grid_spans(row)), expected + 2)

    def test_w4_zero_class_day_week(self):
        week_days = {
            date(2026, 10, 5): "rest",
            date(2026, 10, 6): "rest",
            date(2026, 10, 7): "rest",
            date(2026, 10, 8): "rest",
            date(2026, 10, 9): "rest",
            date(2026, 10, 10): "rest",
            date(2026, 10, 11): "rest",
        }
        content = _weekly_content(
            theme="国庆周",
            det=[
                _det(day, day_state="rest", plan_state="none_required")
                for day in week_days
            ],
        )
        view = _weekly_view(
            week_number=2,
            term_start=date(2026, 9, 28),
            term_end=date(2026, 10, 18),
            week_days=week_days,
            content=content,
        )
        self.assertEqual(len(view["columns"]), 5)
        data = docx.generate_weekly_export_docx([view])
        _, root = _open(data)
        table = _tables(root)[0]
        rows = table.findall(docx._w("tr"))
        self.assertEqual(len(_grid_spans(rows[0])), 7)
        # 5 fixed holiday columns x (晨间谈话 + 集体活动) data cells.
        self.assertEqual(_text(table).count(docx._HOLIDAY_MARKER), 10)
        # Header = term range INTERSECT actual week (section 11.7 option 1).
        self.assertIn("2026 年 10 月5日——10月11日", _text(root))

    def test_w5_multi_week_order_page_breaks_and_numbering(self):
        views = [
            _weekly_view(plan_id="wa", week_number=1),
            _weekly_view(plan_id="wb", week_number=2),
            _weekly_view(plan_id="wc", week_number=3),
        ]
        data = docx.generate_weekly_export_docx(views)
        _, root = _open(data)
        self.assertEqual(len(_tables(root)), 3)
        self.assertEqual(len(_page_breaks(root)), 2)
        # Business content slots must not inherit the template auto-numbering.
        self.assertEqual(len(root.findall(f".//{docx._w('numPr')}")), 0)
        # Each week has its own header paragraph with its own week numeral.
        text = _text(root)
        for numeral in ("一", "二", "三"):
            self.assertIn(f"第（{numeral}）周", text)
        self.assertEqual(text.count("本周重点内容"), 3)
        for residue in ("SYNTHETIC-TEACHER-RESIDUE-A", "SYNTHETIC-TEACHER-RESIDUE-B", "老狼老狼几点了"):
            self.assertNotIn(residue, text, residue)

    def test_w4_outside_term_placeholder_empty_not_holiday(self):
        # Term starts on a Thursday: Mon-Wed are outside the term and must be
        # empty placeholders, never labelled as holidays.
        week_days = {date(2026, 9, 3): "teaching", date(2026, 9, 4): "teaching"}
        view = _weekly_view(
            week_days=week_days,
            term_start=date(2026, 9, 3),
            term_end=date(2026, 9, 30),
            content=_weekly_content(det=[]),
        )
        self.assertEqual(len(view["columns"]), 5)
        data = docx.generate_weekly_export_docx([view])
        _, root = _open(data)
        table = _tables(root)[0]
        rows = table.findall(docx._w("tr"))
        # Data cells 2..6 = Mon..Fri; Mon/Tue are outside the term.
        self.assertEqual(_cells_text(rows[1], 2), "")
        self.assertEqual(_cells_text(rows[1], 3), "")
        self.assertNotIn(docx._HOLIDAY_MARKER, _text(table))

    def test_w6_confirmed_snapshot_fields(self):
        data = docx.generate_weekly_export_docx([_weekly_view()])
        _, root = _open(data)
        table = _tables(root)[0]
        text = _text(table)
        # Two collective + one free choice slot from the confirmed snapshot;
        # weekly Word keeps the names and objectives only.
        self.assertIn("集体游戏：1.《老狼》", text)
        self.assertIn("自主游戏：《圈圈乐》", text)
        self.assertIn("目标1", text)
        self.assertNotIn("指导1", text)
        self.assertNotIn("重点1", text)
        # Focus area, materials and weekly columns map field by field; the
        # fixed focus row has no support-strategy line.
        self.assertIn("攀爬区", text)
        self.assertIn("区域目标", text)
        self.assertIn("区域指导", text)
        self.assertNotIn("区域支持", text)
        self.assertNotIn("支持策略：", text)
        self.assertIn("纸杯、托盘", text)
        self.assertIn("本周重点内容", text)
        self.assertIn("环境创设内容", text)
        self.assertIn("生活习惯内容", text)
        self.assertIn("家园共育内容", text)
        # Header fields.
        self.assertIn("阳光园每周工作计划表", text + _text(root))
        self.assertIn("我是中班小朋友", _text(root))
        self.assertIn("甲老师", _text(root))
        self.assertIn("丙老师", _text(root))
        for residue in ("SYNTHETIC-TEACHER-RESIDUE-A", "SYNTHETIC-TEACHER-RESIDUE-B", "老狼老狼几点了", "我是班级小主人", "国庆放假"):
            self.assertNotIn(residue, _text(root), residue)

    def test_w6_weekly_key_focus_strips_only_line_start_whitespace(self):
        """本周重点 starts flush left without mutating the stored source text.

        The template's 本周重点 cell applies Word's List Paragraph style (a5)
        with a 720-twip left indent.  Every exported 1./2./3. line and natural
        hard-break line drifted right because the style survived the cell
        rewrite.  At render time each line is also lstripped so pasted ASCII
        spaces, ideographic spaces and tabs cannot offset it again.  Only the
        line start is removed: interior double spaces, trailing text, blank
        lines, literal numbering and the stored source stay intact.
        """
        lines = [
            " 1. 观察前导空格",
            "\u3000 2. 全角空格开头",
            "\t3. 制表符开头",
            " 4. 保留  内部双空格",
            "  \u3000\t",
            "  5. 空行后的段落",
        ]
        expected = [
            "1. 观察前导空格",
            "2. 全角空格开头",
            "3. 制表符开头",
            "4. 保留  内部双空格",
            "",
            "5. 空行后的段落",
            "",
        ]
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=repr(newline)):
                source = newline.join(lines) + newline
                view = _weekly_view(
                    content=_weekly_content(
                        columns={
                            "key_week_focus": source,
                            "environment_setup": "  环境 原文",
                            "habit_culture": "\t习惯 原文",
                            "home_cooperation": "\u3000家园 原文",
                        }
                    )
                )
                data = docx.generate_weekly_export_docx([view])
                archive, root = _open(data)
                styles = etree.fromstring(archive.read("word/styles.xml"))
                rows = _tables(root)[0].findall(docx._w("tr"))
                focus_cell = rows[5].findall(docx._w("tc"))[1]
                environment_cell = rows[6].findall(docx._w("tc"))[1]

                focus_paragraphs = focus_cell.findall(docx._w("p"))
                exported = [_text(paragraph) for paragraph in focus_paragraphs]
                self.assertEqual(exported, expected)
                self.assertIn("保留  内部双空格", exported[3])
                # Generation must never rewrite the stored teacher text.
                self.assertEqual(
                    view["weekly_columns"]["key_week_focus"], source
                )
                self.assertEqual(focus_cell.findall(f".//{docx._w('numPr')}"), [])
                for paragraph in focus_paragraphs:
                    indent = _effective_indent(styles, paragraph)
                    for name in ("left", "start", "firstLine", "hanging"):
                        self.assertIn(
                            indent.get(name), (None, "", "0"), (name, indent)
                        )
                for paragraph in environment_cell.findall(docx._w("p")):
                    indent = _effective_indent(styles, paragraph)
                    for name in ("left", "start", "firstLine", "hanging"):
                        self.assertIn(
                            indent.get(name), (None, "", "0"), (name, indent)
                        )
                # Only 本周重点 is lstripped; the other short columns keep
                # their leading whitespace, content and plain body start.
                self.assertEqual(
                    _text(rows[6].findall(docx._w("tc"))[1]), "  环境 原文"
                )
                self.assertEqual(
                    _text(rows[7].findall(docx._w("tc"))[1]), "\t习惯 原文"
                )
                self.assertEqual(
                    _text(rows[8].findall(docx._w("tc"))[1]), "\u3000家园 原文"
                )

    def test_w6_weekly_short_column_rows_never_split_across_pages(self):
        """A short weekly column keeps its label and content on one page.

        Real two-page output was splitting the last row so 生活习惯培养's label
        cell landed on the next page without its content.  Every short column row
        must carry ``cantSplit`` so the label can never be cut away from its body.
        """
        data = docx.generate_weekly_export_docx([_weekly_view()])
        _, root = _open(data)
        table = _tables(root)[0]
        rows = table.findall(f".//{docx._w('tr')}")
        column_rows = rows[5:9]
        self.assertEqual(len(column_rows), 4)
        for index, row in enumerate(column_rows):
            tr_pr = row.find(docx._w("trPr"))
            self.assertIsNotNone(tr_pr, f"row {index} has no trPr")
            self.assertIsNotNone(
                tr_pr.find(docx._w("cantSplit")),
                f"weekly column row {index} would split across a page",
            )
        # The label text stays in the same row as its content.
        text = _text(table)
        for label in ("生活习惯", "家园共育"):
            self.assertIn(label, text)

    def test_w6_materials_are_packed_compactly_without_losing_items(self):
        """Many materials share lines instead of one item per line.

        One line per item is what pushed a real week's materials onto a second
        page.  Consecutive items now share a line up to a comfortable width, and
        every original item is still present verbatim (no truncation, no rewrite).
        """
        items = [
            "红色卡纸", "绿色卡纸", "安全剪刀", "固体胶", "树叶", "水彩笔",
            "调色盘", "抹布", "围裙", "小篮子",
        ]
        materials = "\n".join(items)
        lines = docx._compact_material_lines(materials)
        self.assertLess(len(lines), len(items), lines)
        joined = "、".join(lines)
        for item in items:
            self.assertIn(item, joined, item)
        # Nothing but the separator was added.
        self.assertEqual(
            "".join(lines).replace("、", ""), "".join(items)
        )

    def test_w6_single_material_line_is_unchanged(self):
        self.assertEqual(
            docx._compact_material_lines("纸杯、托盘"), ["纸杯、托盘"]
        )
        self.assertEqual(docx._compact_material_lines(""), [])

    def test_w6_header_includes_grade_and_class(self):
        data = docx.generate_weekly_export_docx(
            [_weekly_view(grade="大班", class_name="向日葵班")]
        )
        _, root = _open(data)
        text = _text(root)
        self.assertIn("班级：大班 向日葵班", text)
        # Empty parts are filtered, still joined by a single space.
        no_grade = docx.generate_weekly_export_docx(
            [_weekly_view(grade="", class_name="向日葵班")]
        )
        _, no_grade_root = _open(no_grade)
        self.assertIn("班级：向日葵班", _text(no_grade_root))
        no_class = docx.generate_weekly_export_docx(
            [_weekly_view(grade="大班", class_name="")]
        )
        _, no_class_root = _open(no_class)
        self.assertIn("班级：大班", _text(no_class_root))

    def test_output_zip_preserves_other_members_and_template_hash(self):
        data = docx.generate_weekly_export_docx([_weekly_view()])
        with zipfile.ZipFile(io.BytesIO(data)) as out:
            with zipfile.ZipFile(docx.WEEKLY_TEMPLATE) as source:
                self.assertEqual(sorted(out.namelist()), sorted(source.namelist()))
                for info in source.infolist():
                    if info.filename != "word/document.xml":
                        self.assertEqual(out.read(info.filename), source.read(info.filename))
        self.assertEqual(
            hashlib.sha256(docx.WEEKLY_TEMPLATE.read_bytes()).hexdigest(),
            docx.WEEKLY_TEMPLATE_SHA256,
        )


# ---------------------------------------------------------------------------
# dispatch / guard rails
# ---------------------------------------------------------------------------


class DispatchTests(unittest.TestCase):
    def test_empty_views_rejected(self):
        with self.assertRaises(docx.WordExportError):
            docx.generate_daily_export_docx([])
        with self.assertRaises(docx.WordExportError):
            docx.generate_weekly_export_docx([])

    def test_dispatch_by_kind(self):
        daily = docx.generate_export_docx(mapping.KIND_DAILY, [_daily_view()])
        weekly = docx.generate_export_docx(mapping.KIND_WEEKLY, [_weekly_view()])
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(daily)))
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(weekly)))

    def test_unknown_kind_rejected(self):
        with self.assertRaises(docx.WordExportError):
            docx.generate_export_docx("nope", [_daily_view()])


def _cells_text(row, index):
    cells = row.findall(docx._w("tc"))
    return _text(cells[index])


def _reflection_row(table):
    """Rows whose left cell carries the fixed "一日活动反思：" label."""
    return [
        row
        for row in table.findall(docx._w("tr"))
        if "一日活动反思：" in _cells_text(row, 0)
    ]


if __name__ == "__main__":
    unittest.main()


class WeeklyFeedback20261213Tests(unittest.TestCase):
    def test_weekly_header_omits_term_name_and_label(self):
        view = _weekly_view()
        view["header"]["term_name"] = "2026 年秋季学期"
        data = docx.generate_weekly_export_docx([view])
        _, root = _open(data)
        text = _text(root)
        self.assertNotIn("学期：", text)
        self.assertNotIn("2026 年秋季学期", text)
        self.assertIn("主题名称：《我是中班小朋友》", text)
        self.assertIn("班级：中班 中一", text)
        self.assertIn("第（一）周", text)

    def test_material_area_lines_stay_on_their_own_line(self):
        materials = (
            "美工区：彩纸、剪刀、胶棒\n"
            "建构区：积木、纸盒、胶带"
        )
        data = docx.generate_weekly_export_docx([
            _weekly_view(content=_weekly_content(materials=materials))
        ])
        _, root = _open(data)
        text = _text(root)
        self.assertIn("材料：美工区：彩纸、剪刀、胶棒", text)
        self.assertIn("建构区：积木、纸盒、胶带", text)
        self.assertNotIn("胶棒、建构区", text)

    def test_empty_historical_objective_is_not_rendered_as_empty_parentheses(self):
        content = _weekly_content()
        content["outdoor_game_slots"]["free_choice_1"] = {
            **content["outdoor_game_slots"]["free_choice_1"],
            "shared_objectives": "",
        }
        data = docx.generate_weekly_export_docx([_weekly_view(content=content)])
        _, root = _open(data)
        text = _text(root)
        self.assertIn("自主游戏：《圈圈乐》", text)
        self.assertNotIn("（目标：）", text)


def test_material_display_keeps_three_to_five_items_per_line():
    lines = docx._compact_material_lines(
        "黏土\n彩纸\n剪刀\n胶棒\n纸盘\n冬至食物图片\n小标签"
    )
    assert [len(line.split("、")) for line in lines] == [4, 3]
    assert "、".join(lines)
