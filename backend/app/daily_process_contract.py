"""#23 daily process contract: split cleanup and one-step adapt changes.

Pure text rules shared by the local AI candidate validation and the Word
mapping. No database, no model calls, no I/O.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any


class DailyProcessContractError(ValueError):
    """A candidate violates the #23 process contract."""


_NUMBER_RE = re.compile(
    r"^[ \t\u3000]*(?:[（(](?:[一二三四五六七八九十百]+|\d{1,3})[)）]|"
    r"(?:[一二三四五六七八九十百]+|\d{1,3})(?:[、)）]|[.．](?!\d)))[ \t\u3000]*",
    re.MULTILINE,
)
_CLEANUP_DROP = re.compile(r"[\s，。、；：！？,.;:!?()（）\[\]【】“”\"'‘’·…—-]")
# Structural numbering is normalized only at the start of a line.  This lets a
# split candidate change 一、 to 1. (or （一） to (1)) while preserving the
# level/order, but never touches digits inside the body text.
_CN_OR_AR_NUMBER = r"(?:[一二三四五六七八九十百]+|\d{1,3})"
_PAREN_NUMBER_RE = re.compile(
    rf"^[ \t\u3000]*[（(]{_CN_OR_AR_NUMBER}[)）]", re.MULTILINE
)
_LINE_NUMBER_RE = re.compile(
    rf"^[ \t\u3000]*{_CN_OR_AR_NUMBER}(?:[、)）]|[.．](?!\d))",
    re.MULTILINE,
)
# Pasting a lesson often leaves the first numbered item on its heading line.
# Treat only these explicit section labels as boundaries during split checks;
# numbers after arbitrary colons (dialogue, measurements, times) stay factual.
_SPLIT_HEADING_RE = re.compile(
    r"^([ \t\u3000]*活动(?:目标|准备|重点|难点|过程)[ \t\u3000]*[:：])[ \t\u3000]*",
    re.MULTILINE,
)
_LABELED_SPLIT_FIELDS = {
    "活动主题": "theme",
    "活动目标": "objectives",
    "活动准备": "preparation",
    "活动重点": "key_points",
    "活动难点": "difficult_points",
    "活动过程": "process",
}
_LABELED_SPLIT_RE = re.compile(
    r"^[ \t\u3000]*(活动主题|活动目标|活动准备|活动重点|活动难点|活动过程)[ \t\u3000]*[:：][ \t\u3000]*",
    re.MULTILINE,
)
_EXTRA_SPLIT_SECTION_RE = re.compile(
    r"^[ \t\u3000]*(?:(?:活动|教学|课后|课外)?(?:反思|延伸|评价|小结|总结)|"
    r"延伸活动|设计意图|效果分析|注意事项|附录|附件)[ \t\u3000\r]*$",
    re.MULTILINE,
)
# The Word lesson template uses exactly these two private-use glyphs as
# formatting-only bullets, always at a line start and normally followed by a
# tab.  Only this decoration is removed for split comparison; private-use
# characters anywhere else stay part of the teaching text.
_WORD_BULLET_RE = re.compile(
    r"^[ \t\u3000]*(?:[\uf06c\uf0d8][ \t\u3000]*)+",
    re.MULTILINE,
)
# Word copies use U+F06C for top-level lesson stages in 活动过程 and U+F0D8
# for nested suggestions.  The process formatter converts the former to
# 一、二、… (only when the source has no Chinese level one yet) and drops the
# latter as decoration, so the editor can select real stages.
_WORD_TOP_BULLET_RE = re.compile(
    r"^[ \t\u3000]*\uf06c[ \t\u3000]*", re.MULTILINE
)
_WORD_SUB_BULLET_RE = re.compile(
    r"^[ \t\u3000]*\uf0d8[ \t\u3000]*", re.MULTILINE
)
# Additional decorative glyphs sometimes prefix the post-process sections.
# Line-start decorations, including the textbook operation bullet ●, are
# removed on every line of a multiline comparison view.
_WORD_SECTION_DECORATION_RE = re.compile(
    r"^[ \t\u3000]*(?:[\ue000-\uf8ff◆◇■□●○★☆▲△▶►✓✔•·※]+[ \t\u3000]*)+",
    re.MULTILINE,
)
_OUTLINE_TAIL_RE = re.compile(
    r"^[ \t\u3000]*(?:建议|教学建议|活动建议|课后建议|活动延伸|延伸活动|"
    r"温馨提示|注意事项|附录|附件|参考资料|教学变式|活动变式|课时调整|"
    r"材料替代|动作说明|动作要领|队形说明|领域渗透|游戏玩法说明|玩法说明|"
    r"规则说明|材料清单)[ \t\u3000]*[:：]?[ \t\u3000]*$"
)
_WORD_COPYRIGHT_STRONG_RE = re.compile(
    r"(?:版权|原创出品|未经|授权|转载|©|\(c\)|本内容为)"
)
_WORD_PUBLICATION_RE = re.compile(
    r"(?:出版|发行|主编|编委|基金|项目|机构|中心|学院|学校)"
)
_WORD_LEADING_PUNCT_RE = re.compile(
    r"^[ \t\u3000]*[，。、；：！？,.!?;:）)\]】》]"
)
_WORD_QUESTION_LABEL_RE = re.compile(
    r"^[ \t\u3000]*(?:——|—|--)?[ \t\u3000]*"
    r"(?:师幼提问|教师提问|提问)"
    r"[ \t\u3000]*(?:[（(][^）)\n]{0,16}[）)])?[ \t\u3000]*[:：][ \t\u3000]*"
    r"(?P<body>.*)$"
)
_WORD_QUESTION_ANSWER_RE = re.compile(
    r"^(?P<question>.*?)[（(](?P<answer>[^（）()]+)[）)]\s*$"
)
_WORD_PRESET_ANSWER_PREFIX_RE = re.compile(
    r"^(?:预设回答|预设回应|预设|回答|应答)[ \t\u3000]*[:：][ \t\u3000]*"
)
_WORD_DIRECT_SPEECH_RE = re.compile(
    r"^[ \t\u3000]*(?:——|—|--)[ \t\u3000]*(?P<body>.*)$"
)
_WORD_DIRECT_NON_SPEECH_RE = re.compile(
    r"^(?:活动建议|活动延伸|温馨提示|小结|总结|说明|提示|要求|规则|玩法|注意)"
    r"(?:[ \t\u3000]*[:：]|[ \t\u3000]*$)"
)
_WORD_ANSWER_PREFIX_RE = re.compile(
    r"^(?:预设回答|预设回应|预设|幼儿回答|幼儿|孩子|小朋友|回答|答|幼)"
    r"[ \t\u3000]*[:：]?[ \t\u3000]*"
)
# Teacher actions / labels that must never be emitted as a child answer.
_WORD_NON_ANSWER_MARKER_RE = re.compile(
    r"(?:重点|难点|目标|准备|建议|提示|说明|备注|注意|"
    r"教师|老师|出示|拿出|播放|指导|引导|示范|操作|观看|观察|"
    r"倾听|记录|布置|发放|整理|收起)"
)
_WORD_SPLIT_HEADINGS = (
    "活动目标",
    "活动重难点",
    "活动准备",
    "活动过程",
)
_WORD_KNOWN_HEADINGS = (
    "活动主题",
    "活动目标",
    "活动重难点",
    "活动重点",
    "活动难点",
    "活动准备",
    "活动过程",
)
_WORD_HEADING_RE = re.compile(
    r"^[ \t\u3000]*(" + "|".join(_WORD_KNOWN_HEADINGS) + r")"
    r"[ \t\u3000]*[:：]?[ \t\u3000]*$"
)
_WORD_HEADING_PREFIX_RE = re.compile(
    r"^[ \t\u3000]*(?:" + "|".join(_WORD_KNOWN_HEADINGS) + r")"
    r"[ \t\u3000]*[:：]"
)
_WORD_EXTRA_SECTION_LABEL_RE = re.compile(
    r"^[ \t\u3000]*(?:活动|教学|课后|课外)?"
    r"(?:反思|延伸|评价|总结|安排|设计|效果|注意|附录|附件)"
    r"[^:：]{0,12}[:：]"
)
# Only a confidently recognizable grade/domain line is treated as metadata.
# This keeps an extra factual preamble line from being silently dropped.
_WORD_GRADE_TOKENS = (
    "托班",
    "小班",
    "中班",
    "大班",
    "混龄",
    "学前",
    "幼小衔接",
)
_WORD_DOMAIN_TOKENS = (
    "健康",
    "语言",
    "社会",
    "科学",
    "艺术",
    "美术",
    "音乐",
    "体育",
    "数学",
    "英语",
    "综合",
    "主题",
    "绘本",
)
# Sections that follow 活动过程 in a complete lesson plan.  They are not part
# of the process field; the raw lesson keeps them untouched.
_WORD_POST_PROCESS_SECTION_RE = re.compile(
    r"^[ \t\u3000]*(?:温馨提示|活动延伸|延伸活动|区域活动|日常活动|"
    r"活动反思|教学反思|课后反思|活动评价|效果分析|设计意图|注意事项|"
    r"环境创设|家园共育|附录|附件)[ \t\u3000]*(?:[:：].*)?$"
)
_WORD_METADATA_SEPARATOR_RE = re.compile(
    r"[ \t\u3000&＆、,，/／+＋（）()]+"
)
_WORD_KEY_LABEL_RE = re.compile(r"^重点[ \t\u3000]*[:：][ \t\u3000]*")
_WORD_DIFFICULT_LABEL_RE = re.compile(r"^难点[ \t\u3000]*[:：][ \t\u3000]*")
_WORD_ROLE_LABEL_RE = re.compile(
    r"^(师|幼|教师|幼儿|师幼|小朋友|孩子)[ \t\u3000]*[:：]"
)
# The 2026-12-09 textbook layout is a plain-text lesson with a numbered item
# title, bare section headings (目标 / 准备 / 重难点分析 / 过程 / 建议) and a
# 建议 tail containing 教学变式 / 活动延伸 / 领域渗透.  Only this exact
# structure is accepted; two lessons, missing/duplicated sections or an
# unknown heading order abstain instead of guessing.
_TEXTBOOK_TITLE_RE = re.compile(
    r"^[ \t\u3000]*(?:基本活动|其他活动|开学活动)[ \t\u3000]*"
    r"(?:(?:[0-9０-９一二三四五六七八九十LlTtＬ]+)[ \t\u3000]*)?"
    r"[ \t\u3000:：、．.]+(?P<theme>.+?)[ \t\u3000]*$"
)
_TEXTBOOK_SECTION_RE = re.compile(
    r"^[ \t\u3000]*(目标|准备|重难点分析|重难点|过程|建议|活动建议)"
    r"[ \t\u3000]*[:：]?[ \t\u3000]*$"
)
# One textbook lesson has the 目标 heading glued to its first objective
# ("目标知道…").  Only this exact prefix is accepted, and only when the explicit
# title and the later ordered sections make the reading unambiguous.
_TEXTBOOK_INLINE_TARGET_RE = re.compile(
    r"^[ \t\u3000]*目标[ \t\u3000]*[:：]?[ \t\u3000]*(?P<inline>\S.*)$"
)
_TEXTBOOK_ORDER = ("目标", "准备", "重难点分析", "过程", "建议")
_TEXTBOOK_POINT_NUMBER = r"(?:[0-9０-９]+|[一二三四五六七八九十百]+|[LlTtＬ])"
_TEXTBOOK_POINT_RE = re.compile(
    r"^[ \t\u3000]*(?:(?:" + _TEXTBOOK_POINT_NUMBER + r")"
    r"[ \t\u3000]*[．.、，,]?[ \t\u3000]*"
    r"(?:[·•●◆◇■□▪▫◦○][ \t\u3000]*)*|"
    r"[（(][0-9０-９一二三四五六七八九十]+[)）][ \t\u3000]*)?"
    r"(?P<label>重点|难点)[ \t\u3000]*[:：][ \t\u3000]*(?P<value>.*)$"
)
# A combined "重难点：" line has no reliable key/difficult split.  It is kept
# as the key field and the difficult field stays empty (the same missing-field
# contract used when a lesson writes only one of the two points).
_TEXTBOOK_COMBINED_POINT_RE = re.compile(
    r"^[ \t\u3000]*重难点[ \t\u3000]*[:：][ \t\u3000]*(?P<value>.*)$"
)
# Multiple 儿歌:/故事: blocks fused into one process line are an OCR-joined
# appendix; the lesson end cannot be determined reliably.  A single story
# inside a normal process is still legitimate and is not matched here.
_TEXTBOOK_FUSED_APPENDIX_RE = re.compile(
    r"(?:儿歌|故事)[ \t\u3000]*[:：]"
)
# Some rows fuse a schedule/appendix label into the last process line.  The
# prefix before the label is still lesson content; the rest is tail.
_TEXTBOOK_INLINE_BOUNDARY_RE = re.compile(
    r"(?:附歌曲|附录|附件|今日活动安排|一日活动安排|附)"
    r"[ \t\u3000]*(?:[:：（(])"
)
# A missing 准备 heading is recovered only when an unmistakable preparation
# item (经验准备 / 物质准备 / 材料准备 / 教具…) starts before the next section.
_TEXTBOOK_PREP_START_RE = re.compile(
    r"^[ \t\u3000]*(?:(?:" + _TEXTBOOK_POINT_NUMBER + r")"
    r"[ \t\u3000]*[．.、]?[ \t\u3000]*|"
    r"[（(][0-9０-９一二三四五六七八九十]+[)）][ \t\u3000]*)?"
    r"(?:经验准备|物质准备|材料准备|环境准备|心理准备|知识准备|"
    r"教具准备|学具准备|场地准备|课件准备|纸面教具)"
)
# A bare or inline 建议 / 教学变式 / 活动延伸 / 领域渗透 / appendix line without
# an explicit 建议 heading still marks the end of 过程, so suggestions never
# leak into the field.  The textbook also numbers these tail sections
# ("1．教学变式：…"), so an optional item number is accepted.
_TEXTBOOK_BOUNDARY_RE = re.compile(
    r"^[ \t\u3000]*(?:(?:[0-9０-９]+|[一二三四五六七八九十百]+|[（(]"
    r"[0-9０-９一二三四五六七八九十]+[)）])[ \t\u3000]*[．.、][ \t\u3000]*)?"
    r"(?:建议|活动建议|教学变式|活动延伸|领域渗透|附歌曲|附录|附件|"
    r"今日活动安排|一日活动安排|附)"
    r"[ \t\u3000]*(?:[:：（(].*)?$"
)
# Full-width Arabic stage numbers ("１．导入" / "1．导入") are the textbook's
# top-level 环节 convention.  OCR sometimes turns the leading 1 into L/l.
_TEXTBOOK_STAGE_RE = re.compile(
    r"^[ \t\u3000]*(?P<number>[0-9０-９]{1,3}|[LlTtＬ])[ \t\u3000]*"
    r"(?P<mark>[．.、])[ \t\u3000]*(?P<body>.*)$"
)
_TEXTBOOK_BULLET_RE = re.compile(r"^[ \t\u3000]*[●◆◇■□▪▫◦○][ \t\u3000]*")
_TEXTBOOK_DASH_RE = re.compile(r"^[ \t\u3000]*(?:——|—|--|－)[ \t\u3000]*")
_TEXTBOOK_SPEECH_LABEL_RE = re.compile(
    r"^(?P<label>师幼提问|教师提问|提问|追问|教师|老师|师幼|师|幼儿|小朋友|孩子|幼)"
    r"[ \t\u3000]*(?:[（(][^）)\n]{0,16}[）)])?[ \t\u3000]*[:：][ \t\u3000]*"
)
_TEXTBOOK_CHILD_LABELS = frozenset({"幼儿", "小朋友", "孩子", "幼"})
_WORD_LINE_LABEL_RE = re.compile(r"^([^:：\n]{1,24})[ \t\u3000]*[:：]")
# Numeric/unit/letter characters and private-use symbols are fact-bearing.
# The two known line-start Word bullets are removed before this check; any
# private-use character that survives is body content.  A typo-only cleanup may
# change other characters, but these must stay in the same order and count.
_SENSITIVE_RE = re.compile(
    r"[0-9０-９A-Za-z一二三四五六七八九十百千万两"
    r"厘米毫米分秒时岁个张把块条只片次遍组人\ue000-\uf8ff]"
)
# Unit/letter marks keep material and measurement wording stable, but Chinese
# numeral characters alone are excluded: "一起" is ordinary dialogue, while
# "两片" is still caught by the quantity token check below.
_FACT_MARK_RE = re.compile(
    r"[0-9０-９A-Za-z厘米毫米分秒时岁个张把块条只片次遍组人\ue000-\uf8ff]"
)
# A real Word lesson often writes dialogue as "——师幼提问（预设回答）：…"
# or "教师：… / 幼儿：…".  The speaker label and the preset marker are
# formatting, not lesson facts: the final process may split the same speech
# into separate "师：/幼：" lines.  Normalising only these line-start labels
# keeps every spoken word, material and number in the comparison while
# accepting the required hierarchy.
_SPLIT_DIALOGUE_LABEL_RE = re.compile(
    r"^[ \t\u3000]*(?:(?:——|—|--)[ \t\u3000]*)?"
    r"(?:师幼提问|师幼问答|教师提问|幼儿回答|预设回答|预设回应|预设|"
    r"提问|追问|师|教师|幼|幼儿|师幼|小朋友|孩子|活动小结|小结|总结)"
    r"[ \t\u3000]*(?:[（(][^）)\n]{0,12}[）)])?[ \t\u3000]*[:：][ \t\u3000]*",
    re.MULTILINE,
)
_SPLIT_PRESET_MARK_RE = re.compile(
    r"[（(][ \t\u3000]*(?:预设|预设回答|预设回应|回答|应答)[ \t\u3000]*[）)]"
)
_SPLIT_DASH_PREFIX_RE = re.compile(
    r"^[ \t\u3000]*(?:——|—|--)+[ \t\u3000]*", re.MULTILINE
)
# Key-fact tokens for the formatting-tolerant long-field fallback.  Only
# digits (with an optional unit) and Latin runs are compared here; common
# Chinese numeral characters such as 一起 are dialogue wording, not a key fact.
_KEY_FACT_RE = re.compile(
    r"\d{1,3}[ \t\u3000]*(?:厘米|毫米|分钟|小时|公斤|千克|毫升|米|分|秒|时|岁|"
    r"个|张|把|块|条|只|片|次|遍|组|人)?"
    r"|[A-Za-z]+"
)
# A Chinese quantity ("两片", "三张") is fact-bearing, while the same numeral
# character inside ordinary dialogue ("一起", "第一") is not.
_CN_QUANTITY_RE = re.compile(
    r"[一二三四五六七八九十百千万两]+[ \t\u3000]*"
    r"(?:厘米|毫米|分钟|小时|公斤|千克|毫升|米|分|秒|时|岁|天|年|月|周|日|"
    r"个|张|把|块|条|只|片|次|遍|组|人|种|类|份|杯|盒|双|对|排|行|层|步|圈|"
    r"节|页|道|题|声)"
)
_FORMAT_FACT_RE = re.compile(
    rf"(?:{_KEY_FACT_RE.pattern})|(?:{_CN_QUANTITY_RE.pattern})"
)
# Explicit single-stage operation convention shared with the editor:
# "【修改环节:N】要求" replaces top-level stage N, "【新增环节:N】要求"
# inserts after stage N (0 = before the first stage).  Free-form instructions
# without this prefix keep the existing whole-process patch flow.
_EXPLICIT_ADAPT_RE = re.compile(
    r"^[ \t\u3000]*【[ \t\u3000]*(修改|新增)[ \t\u3000]*环节"
    r"[ \t\u3000]*[:：][ \t\u3000]*(\d{1,3})[ \t\u3000]*】[ \t\u3000]*"
)


def _normalize_structural_numbers(text: str) -> str:
    if not isinstance(text, str):
        return text
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _PAREN_NUMBER_RE.sub("@2@", normalized)
    normalized = _LINE_NUMBER_RE.sub("@1@", normalized)
    return normalized


def _sensitive(text: str) -> str:
    return "".join(_SENSITIVE_RE.findall(_normalize_structural_numbers(text)))


def _is_subsequence(needle: str, haystack: str) -> bool:
    if not needle:
        return True
    iterator = iter(haystack)
    return all(character in iterator for character in needle)


def _format_facts(text: str) -> list[str]:
    return [
        match.group(0)
        for match in _FORMAT_FACT_RE.finditer(_CLEANUP_DROP.sub("", text))
    ]


def _fact_marks(text: str) -> str:
    return "".join(_FACT_MARK_RE.findall(_normalize_structural_numbers(text)))


def _normalize_split_dialogue(text: str) -> str:
    """Drop only speaker/preset/summary labels used by the lesson template."""
    if not isinstance(text, str) or not text:
        return text
    normalized = _SPLIT_PRESET_MARK_RE.sub("", text)
    normalized = _SPLIT_DIALOGUE_LABEL_RE.sub("", normalized)
    return _SPLIT_DASH_PREFIX_RE.sub("", normalized)


def _split_word_bullets_view(
    text: str, *, tolerant: bool, stage_bullets: bool
) -> str:
    if not tolerant:
        return _strip_known_word_bullets(text)
    if stage_bullets:
        text = _WORD_TOP_BULLET_RE.sub("@1@", text)
    else:
        text = _WORD_TOP_BULLET_RE.sub("", text)
    text = _WORD_SUB_BULLET_RE.sub("", text)
    return _WORD_SECTION_DECORATION_RE.sub("", text)



@dataclass(frozen=True)
class ProcessStep:
    number: str | None
    body: str
    raw: str


@dataclass(frozen=True)
class _Span:
    start: int
    prefix_end: int
    content_end: int
    next_start: int
    prefix: str
    body: str
    number: str | None
    level: int


def _number_value(number: str | None) -> int:
    if number is None:
        return 0
    if number.isdigit():
        return int(number)
    values = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    if number in values:
        return values[number]
    if len(number) == 2 and number[0] == "十":
        return 10 + values.get(number[1], 0)
    if len(number) == 2 and number[1] == "十":
        return values.get(number[0], 0) * 10
    if len(number) == 3 and number[1] == "十":
        return values.get(number[0], 0) * 10 + values.get(number[2], 0)
    return 0


def _split_spans(text: str) -> list[_Span]:
    """Ordered line-start spans; preserve original offsets, blanks and CRLF."""
    if not isinstance(text, str) or not text.strip():
        return []
    matches = list(_NUMBER_RE.finditer(text))
    spans: list[_Span] = []
    if not matches:
        body = text.rstrip()
        return [
            _Span(0, 0, len(body), len(text), "", body, None, 0)
        ] if body else []
    first = matches[0]
    leading = text[: first.start()].rstrip()
    if leading:
        spans.append(_Span(0, 0, len(leading), first.start(), "", leading, None, 0))
    for position, match in enumerate(matches):
        next_start = matches[position + 1].start() if position + 1 < len(matches) else len(text)
        body_start = match.end()
        body = text[body_start:next_start].rstrip()
        content_end = body_start + len(body)
        prefix = match.group(0)
        number_match = re.search(r"\d{1,3}|[一二三四五六七八九十百]+", prefix)
        number = number_match.group(0) if number_match else None
        level = 2 if ("（" in prefix or "(" in prefix) else 1
        spans.append(
            _Span(
                match.start(),
                match.end(),
                content_end,
                next_start,
                prefix,
                body,
                number,
                level,
            )
        )
    return spans


def adapt_step_index(process: str) -> list[dict[str, Any]]:
    """Stable provider-facing index for the same spans used by the expander."""
    spans = _split_spans(process)
    result: list[dict[str, Any]] = []
    for index, span in enumerate(spans, start=1):
        first_line = span.body.splitlines()[0].strip() if span.body else ""
        next_level = spans[index].level if index < len(spans) else 0
        result.append(
            {
                "index": index,
                "level": span.level,
                "title": first_line[:40],
                "has_children": next_level > span.level,
                "editable": span.level > 0,
            }
        )
    return result


def adapt_stage_index(process: str) -> list[dict[str, Any]]:
    """Stable provider-facing index of top-level 环节 for a 2026-12-09 adapt.

    The new product contract locates one *一级环节* (Chinese/Arabic/whole
    process), so this index must match :func:`process_stages`, not every
    numbered sub-step.  Duplicate stage text therefore still has distinct
    positions; the model never chooses by text.
    """
    stages = process_stages(process)
    result: list[dict[str, Any]] = []
    for stage in stages:
        lines = [line for line in stage.body.splitlines() if line.strip()]
        result.append(
            {
                "index": stage.index,
                "level": 1,
                "title": stage.title[:40],
                "has_children": len(lines) > 1,
            }
        )
    return result


def _reject_embedded_step_numbers(text: str) -> None:
    for line in text.splitlines():
        if _NUMBER_RE.match(line):
            raise DailyProcessContractError(
                "年龄适配补丁 text 只能包含一个环节，不能包含其他编号环节"
            )


def _newline_for(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _normalize_body_newlines(text: str, newline: str) -> str:
    return newline.join(text.splitlines())


def _apply_prefix_renumber(text: str, spans: list[tuple[_Span, int]]) -> str:
    """Replace only the numeral token inside each ordered span's existing prefix."""
    for span, new_number in sorted(spans, key=lambda item: item[0].start, reverse=True):
        prefix = _replace_number(span.prefix, new_number)
        text = text[: span.start] + prefix + text[span.prefix_end :]
    return text


def split_process_steps(text: str) -> list[ProcessStep]:
    if not text or not text.strip():
        return []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    starts = [index for index, line in enumerate(lines) if _NUMBER_RE.match(line)]
    if not starts:
        blocks: list[str] = []
        current: list[str] = []
        for line in lines:
            if line.strip() == "":
                if current:
                    blocks.append("\n".join(current).strip())
                    current = []
            else:
                current.append(line)
        if current:
            blocks.append("\n".join(current).strip())
        return [ProcessStep(None, block, block) for block in blocks if block.strip()]
    steps: list[ProcessStep] = []
    if starts[0] > 0:
        leading = "\n".join(lines[: starts[0]]).strip()
        if leading:
            steps.append(ProcessStep(None, leading, leading))
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        raw = "\n".join(lines[start:end]).strip()
        body = _NUMBER_RE.sub("", raw).strip()
        number_match = re.search(
            r"\d{1,3}|[一二三四五六七八九十百]+",
            _NUMBER_RE.match(raw).group(0),
        )
        number = number_match.group(0) if number_match else None
        steps.append(ProcessStep(number, body, raw))
    return steps


def _identity(step: ProcessStep) -> str:
    # Internal line breaks are content: only CRLF/LF representation and the
    # numbering prefix (already removed from body) are ignored.
    return step.body.replace("\r\n", "\n").replace("\r", "\n").strip()


# Conservative adapt dependency check: a one-step rewrite must not cancel an
# action that an unchanged step still requires for the whole group.
_NEGATED_ACTION_RE = re.compile(
    r"(?:不用|不要求|不要|不需要|无需|不必|不再|不能|不可以|不得|禁止|取消|省略|跳过|"
    r"去掉|删除|停止|不做|不进行|不完成|不练习|不参与|不采用|不使用|"
    r"免做|免去)"
    r"(?:再|继续|重复|进行|完成|练习|做|去|要|需要)?"
)
_ACTION_CLAUSE_END_RE = re.compile(
    r"[，,、。；;：:！!?？\n]|(?:改做|改用|改为|换成|替换为|而|并且|然后)"
)
_CONDITIONAL_ACTION_PREFIX_RE = re.compile(
    r"(?:个别|部分|有的|少数|若干|能力较弱|动作不稳|不敢|害怕|胆小|不愿|不想|"
    r"暂时|稍弱|发展较慢|需要帮助|需要支持|可选择|可以选择|自愿|如果|若|"
    r"对于|针对|当|可以|也可|或|可)(?:[^。；;\n]{0,20})$"
)
_CONDITIONAL_ACTION_CONTEXT_RE = re.compile(
    r"(?:个别|部分|有的|少数|若干|能力较弱|动作不稳|不敢|害怕|胆小|不愿|不想|"
    r"暂时|稍弱|发展较慢|需要帮助|需要支持|可选择|可以选择|自愿|如果|若|"
    r"对于|针对|当|可以|也可|或|可)(?:[^。；;\n]{0,20})$"
)
_NESTED_NEGATION_PREFIX_RE = re.compile(
    r"(?:不用|不要求|不要|不需要|无需|不必|不再|不能|不可以|不得|不可|禁止|"
    r"不许|不准|别|勿)(?:再|继续|重复|进行|完成|练习|做|去|要|需要|可以|可)?$"
)
_NON_EXECUTION_ACTION_CONTEXT_RE = re.compile(
    r"(?:观察|观看|欣赏|倾听|讨论|交流|评价|比较|回忆|说出|指出|介绍|"
    r"注意|小心|保护|照顾|不|没|未|别|勿)"
    r"(?:[^，,。；;！!？?\n]{0,12})$"
)
_ACTION_MEASURE_RE = re.compile(r"一个")
_ACTION_LEADING_FILLERS_RE = re.compile(
    r"^(?:再|继续|重复|进行|完成|练习|做|去|要|需要|把|将|对|给|让|请|要求|组织|安排)+"
)
# Only a small set of generic, single-character action verbs may be removed as
# a verb prefix (for compound action names such as "翻" + "前滚翻").  This is
# deliberately not an arbitrary first-character strip.
_ACTION_VERB_PREFIXES = (
    "翻", "跳", "跑", "爬", "走", "拍", "抛", "投", "接", "踢", "滚", "转",
    "蹲", "站", "坐", "举", "推", "拉", "搬", "搭", "剪", "贴", "画", "唱",
    "说", "听", "看", "读", "写", "数", "比", "找", "拿", "放", "收", "钻",
    "跨", "攀",
)
# “改为不跳” uses a bare negation followed directly by an action verb.  Keep
# this tied to the existing small action-prefix set rather than an open-ended
# verb whitelist.
_SHORT_NEGATED_ACTION_RE = re.compile(
    r"不(?=(?:" + "|".join(_ACTION_VERB_PREFIXES) + r"))"
)
_GENERIC_ACTION_PHRASES = {
    "动作", "活动", "游戏", "练习", "任务", "内容", "步骤", "环节", "过程",
    "材料", "方式", "方法", "规则", "要求", "玩法", "动作要领",
}
# A negation followed by a determiner-led noun/state phrase (for example a
# story character's object or condition) is narration, not a whole-group
# action cancellation.  This intentionally does not enumerate verbs or names.
_STATE_OBJECT_PREFIX_RE = re.compile(
    r"^(?:小|大|这|那|这个|那个|这些|那些)"
)
_STATE_OBJECT_END_RE = re.compile(r"(?:了|的|着|过)$")
_STATE_CHANGE_PREFIX_RE = re.compile(
    r"^(?:长大|变化|需要|明白|知道|懂得|学会|变得|成为|忘记|记得|"
    r"喜欢|害怕|高兴|难过|想要|决定|动机)"
)
_SUPPORT_ACTION_PREFIXES = (
    "催促", "提醒", "提示", "帮助", "协助", "辅助", "鼓励", "表扬", "批评",
    "安抚", "纠正", "要求", "组织", "安排", "关注", "等待", "看护", "保护",
    "照顾", "着急", "担心", "害怕", "紧张", "勉强", "强求", "刻意", "反复",
)


def _action_phrase_variants(clause: str) -> list[str]:
    """Small, literal action phrases only; never invent semantic synonyms."""
    normalized = clause.strip().strip(" 　，,。；;：:")
    if not normalized:
        return []
    normalized = _ACTION_LEADING_FILLERS_RE.sub("", normalized).strip()
    normalized = normalized.strip(" 　，,。；;：:的地")
    variants: list[str] = []
    if normalized:
        variants.append(normalized)
        # A finite verb-prefix construction can describe the same action name
        # ("翻前滚翻" vs "前滚翻"); never strip arbitrary first characters.
        if normalized[0] in _ACTION_VERB_PREFIXES:
            tail = normalized[1:].strip()
            if len(_content(tail)) >= 3:
                variants.append(tail)
        for suffix in ("动作", "活动", "游戏", "练习", "任务", "环节"):
            if normalized.endswith(suffix) and len(normalized) > len(suffix) + 1:
                variants.append(normalized[: -len(suffix)].strip())
    result: list[str] = []
    for variant in variants:
        content = _content(variant)
        if (
            len(content) < 2
            and content not in _ACTION_VERB_PREFIXES
        ) or content in _GENERIC_ACTION_PHRASES:
            continue
        if any(content.startswith(prefix) for prefix in _SUPPORT_ACTION_PREFIXES):
            continue
        if variant not in result:
            result.append(variant)
    return result


def _action_content(text: str) -> str:
    """Compare actions without the single optional “一个” measure construction."""
    return _ACTION_MEASURE_RE.sub("", _content(text))


def _negated_action_phrases(text: str) -> list[str]:
    phrases: list[str] = []
    matches = list(_NEGATED_ACTION_RE.finditer(text)) + list(
        _SHORT_NEGATED_ACTION_RE.finditer(text)
    )
    for match in sorted(matches, key=lambda item: item.start()):
        line_start = text.rfind("\n", 0, match.start()) + 1
        prefix = text[line_start : match.start()]
        if prefix and prefix[-1] in "不没未别勿":
            continue
        if _NESTED_NEGATION_PREFIX_RE.search(prefix):
            continue
        if _CONDITIONAL_ACTION_PREFIX_RE.search(prefix):
            continue
        tail = text[match.end() :]
        stop = _ACTION_CLAUSE_END_RE.search(tail)
        clause = tail[: stop.start()] if stop else tail
        for phrase in _action_phrase_variants(clause):
            content = _content(phrase)
            if _STATE_CHANGE_PREFIX_RE.match(content):
                # A story/child state (“长大了”“明白了”) is not a group action.
                continue
            if (
                _STATE_OBJECT_PREFIX_RE.match(content)
                and _STATE_OBJECT_END_RE.search(content)
            ):
                # “不需要小毯子了” / “不再需要这个了” is an object/state
                # narration, not evidence that the whole class stops an action.
                continue
            if phrase not in phrases:
                phrases.append(phrase)
            if _STATE_OBJECT_END_RE.search(content):
                # “不需要纸张了” must still match an unchanged step that uses
                # the paper; keep the object without the sentence particle.
                stripped = _STATE_OBJECT_END_RE.sub("", phrase).strip()
                if stripped and stripped not in phrases:
                    phrases.append(stripped)
    return phrases


def _phrase_is_core_in_step(step_text: str, phrase: str) -> bool:
    needle = _action_content(phrase)
    if not needle:
        return False
    for clause in re.split(r"[。；;！!？?\n，,]", step_text):
        haystack = _action_content(clause)
        position = haystack.find(needle)
        while position >= 0:
            before = haystack[max(0, position - 24) : position]
            if (
                not _CONDITIONAL_ACTION_CONTEXT_RE.search(before)
                and not _NON_EXECUTION_ACTION_CONTEXT_RE.search(before)
            ):
                return True
            position = haystack.find(needle, position + 1)
    return False


def validate_adapt_dependencies(
    saved: list[ProcessStep],
    final: list[ProcessStep],
) -> None:
    """Reject one-step edits that negate another unchanged required action.

    Conditional support ("个别幼儿暂不…") and teacher support wording are
    deliberately exempt; only explicit, whole-group action cancellation that
    remains contradicted by an unchanged step is rejected.
    """
    matcher = difflib.SequenceMatcher(
        None,
        [_identity(step) for step in saved],
        [_identity(step) for step in final],
        autojunk=False,
    )
    changed_steps: list[ProcessStep] = []
    unchanged_steps: list[ProcessStep] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            unchanged_steps.extend(final[j1:j2])
        elif tag == "replace":
            changed_steps.extend(final[j1:j2])
        elif tag == "insert":
            changed_steps.extend(final[j1:j2])
    for changed_step in changed_steps:
        for phrase in _negated_action_phrases(changed_step.body):
            if any(
                _phrase_is_core_in_step(step.body, phrase)
                for step in unchanged_steps
            ):
                raise DailyProcessContractError(
                    "适龄调整与新步骤取消的动作和未变步骤仍要求不一致："
                    "请改为局部支持、步骤或表达调整，或返回 no_change"
                )


def _content(text: str) -> str:
    return _CLEANUP_DROP.sub("", _normalize_structural_numbers(text))


def _best_local_ratio(needle: str, haystack: str) -> float:
    ratio, _window = _best_local_match(needle, haystack)
    return ratio


def _best_local_match(needle: str, haystack: str) -> tuple[float, str]:
    best = 0.0
    best_window = ""
    length = len(needle)
    for size in range(max(1, length - 2), length + 3):
        if size > len(haystack):
            continue
        for start in range(0, len(haystack) - size + 1):
            window = haystack[start : start + size]
            ratio = difflib.SequenceMatcher(
                None, needle, window, autojunk=False
            ).ratio()
            if ratio > best:
                best = ratio
                best_window = window
                if best >= 0.99:
                    return best, best_window
    return best, best_window


_NUMBER_AFTER = re.compile(
    r"^[ \t]*(?:(?:[一二三四五六七八九十百]+|\d{1,3})(?:[、)）]|[.．](?![0-9A-Za-z]))|"
    r"[（(](?:[一二三四五六七八九十百]+|\d{1,3})[)）])"
)
_ROLE_AFTER = re.compile(r"^[ \t]*(?:师|幼|教师|幼儿)[:：]")
_ROLE_LINE = re.compile(r"^[ \t]*(?:师|幼|教师|幼儿)[:：]")
_ESCAPED_BREAK = re.compile(r"\\+n")
_PATH_TOKEN = re.compile(r"(?:[A-Za-z]:[\\/][^\s，。；：！？、]*|\\\\[^\s，。；：！？、\\]+\\[^\s，。；：！？、]*|[^\s\\/，。；：！？、]+\\[^\s\\/，。；：！？、]+\.[A-Za-z0-9]{1,8}|[^\s\\/，。；：！？、]+\\[^\s\\/，。；：！？、]+\\[^\s\\/，。；：！？、]+)")


def _escape_inside_path(value: str, position: int) -> bool:
    start = max(0, position - 256)
    window = value[start : position + 64]
    if "\\" not in window and "/" not in window:
        return False
    offset = position - start
    return any(
        match.start() < offset < match.end()
        for match in _PATH_TOKEN.finditer(window)
    )


def normalize_ai_text(value: str) -> str:
    """Decode only structurally escaped newlines in an AI text field."""
    if not isinstance(value, str) or ("\\n" not in value and "\\\\n" not in value):
        return value
    if not _ESCAPED_BREAK.search(value):
        return value
    starts_marker = bool(
        _NUMBER_AFTER.match(value[:16]) or _ROLE_AFTER.match(value[:16])
    )
    numbered = 0
    line_start = 0
    scan = 0
    for match in _ESCAPED_BREAK.finditer(value):
        chunk = value[scan : match.start()]
        newline = chunk.rfind("\n")
        if newline >= 0:
            line_start = scan + newline + 1
        after = value[match.end() : match.end() + 64]
        next_char = value[match.end() : match.end() + 1]
        path_internal = _escape_inside_path(value, match.start())
        internal_word = bool(next_char) and next_char.isascii() and next_char.isalpha()
        if _NUMBER_AFTER.match(after) and not path_internal and not internal_word:
            numbered += 1
        scan = match.end()
    parts = []
    cursor = 0
    line_start = 0
    scan = 0
    for match in _ESCAPED_BREAK.finditer(value):
        chunk = value[scan : match.start()]
        newline = chunk.rfind("\n")
        if newline >= 0:
            line_start = scan + newline + 1
        after = value[match.end() : match.end() + 64]
        next_char = value[match.end() : match.end() + 1]
        path_internal = _escape_inside_path(value, match.start())
        internal_word = bool(next_char) and next_char.isascii() and next_char.isalpha()
        role_line = _ROLE_LINE.match(value[line_start : line_start + 16])
        convert = False
        if not path_internal and not internal_word:
            if _ROLE_AFTER.match(after):
                convert = True
            elif role_line:
                convert = True
            elif _NUMBER_AFTER.match(after) and (numbered >= 2 or starts_marker):
                convert = True
        parts.append(value[cursor : match.start()])
        parts.append("\n" if convert else match.group(0))
        cursor = match.end()
        if convert:
            line_start = match.end()
        scan = match.end()
    parts.append(value[cursor:])
    return "".join(parts)


def _normalize_fields(record: dict, keys: tuple[str, ...]) -> None:
    for key in keys:
        if isinstance(record.get(key), str):
            record[key] = normalize_ai_text(record[key])


def normalize_daily_candidate(task_type: str, candidate: dict) -> dict:
    """Normalize only the known text fields of one daily AI candidate."""
    if task_type not in (
        "daily_lesson_split",
        "daily_process_adapt",
        "daily_other_activities",
        "daily_reflection_generate",
    ):
        return candidate
    import copy

    normalized = copy.deepcopy(candidate)
    if task_type == "daily_lesson_split":
        group = normalized.get("group_activity")
        if isinstance(group, dict):
            _normalize_fields(
                group,
                (
                    "theme",
                    "objectives",
                    "preparation",
                    "key_points",
                    "difficult_points",
                    "process",
                ),
            )
        return normalized
    if task_type == "daily_process_adapt":
        group = normalized.get("group_activity")
        if isinstance(group, dict):
            _normalize_fields(group, ("process",))
        else:
            _normalize_fields(normalized, ("process",))
        return normalized
    if task_type == "daily_reflection_generate":
        _normalize_fields(normalized, ("reflection",))
        return normalized
    return _normalize_other(normalized)


def _normalize_other(normalized: dict) -> dict:
    for group in normalized.get("morning_games") or []:
        if not isinstance(group, dict):
            continue
        _normalize_fields(group, ("focus_guidance", "shared_objectives", "guidance_points"))
        for game in group.get("games") or []:
            if isinstance(game, dict):
                _normalize_fields(game, ("name",))
    talk = normalized.get("morning_talk")
    if isinstance(talk, dict):
        _normalize_fields(talk, ("topic", "questions"))
    for group in normalized.get("post_group_games") or []:
        if not isinstance(group, dict):
            continue
        _normalize_fields(
            group,
            ("area", "focus_guidance", "objectives", "guidance", "support_strategy"),
        )
        for game in group.get("games") or []:
            if isinstance(game, dict):
                _normalize_fields(game, ("name",))
    afternoon = normalized.get("afternoon_outdoor")
    if isinstance(afternoon, dict):
        _normalize_fields(
            afternoon,
            ("area", "observation_focus", "objectives", "guidance", "support_strategy"),
        )
        for game in afternoon.get("games") or []:
            if isinstance(game, dict):
                _normalize_fields(game, ("name",))
    return normalized


ADAPT_PATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": ["replace", "insert", "no_change"],
        },
        "step_index": {"type": "integer", "minimum": 1},
        "after_step_index": {"type": "integer", "minimum": 0},
        "text": {"type": "string", "minLength": 1},
    },
    "required": ["operation"],
    "additionalProperties": False,
    "allOf": [
        {
            "if": {"properties": {"operation": {"const": "replace"}}},
            "then": {"required": ["step_index", "text"]},
        },
        {
            "if": {"properties": {"operation": {"const": "insert"}}},
            "then": {"required": ["after_step_index", "text"]},
        },
        {
            "if": {"properties": {"operation": {"const": "no_change"}}},
            "then": {"maxProperties": 1},
        },
    ],
}

ADAPT_PATCH_SCHEMA_V3 = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": ["replace", "insert"],
        },
        "step_index": {"type": "integer", "minimum": 1},
        "after_step_index": {"type": "integer", "minimum": 0},
        "text": {"type": "string", "minLength": 1},
    },
    "required": ["operation"],
    "additionalProperties": False,
    "allOf": [
        {
            "if": {"properties": {"operation": {"const": "replace"}}},
            "then": {"required": ["step_index", "text"]},
        },
        {
            "if": {"properties": {"operation": {"const": "insert"}}},
            "then": {"required": ["after_step_index", "text"]},
        },
    ],
}

_PATCH_KEYS = frozenset({"operation", "step_index", "after_step_index", "text"})
_EXPLICIT_ROLE_MARKER_RE = re.compile(
    r"^([ \t\u3000]*)(教师|幼儿|师|幼)[ \t\u3000]*[（(][ \t\u3000]*"
    r"(?:预设回应|预设回答|预设)[ \t\u3000]*[）)][ \t\u3000]*[:：]",
    re.MULTILINE,
)
_CN_DIGITS = "零一二三四五六七八九"


def _chinese_number(value: int) -> str:
    if value <= 0:
        return str(value)
    if value < 10:
        return _CN_DIGITS[value]
    if value < 20:
        return "十" + (_CN_DIGITS[value - 10] if value > 10 else "")
    if value < 100:
        tens, ones = divmod(value, 10)
        return _CN_DIGITS[tens] + "十" + (_CN_DIGITS[ones] if ones else "")
    return str(value)


def _replace_number(prefix: str, value: int) -> str:
    return re.sub(
        r"[一二三四五六七八九十百]+|\d{1,3}",
        _chinese_number(value) if re.search(r"[一二三四五六七八九十百]", prefix) else str(value),
        prefix,
        count=1,
    )


def _strip_leading_step_number(text: str) -> str:
    match = _NUMBER_RE.match(text)
    if match is not None:
        text = text[match.end() :]
    return text.strip()


@dataclass(frozen=True)
class ExplicitAdaptInstruction:
    operation: str  # replace / insert
    stage_index: int  # replace: 1-based; insert: 0..stage_count
    requirement: str


@dataclass(frozen=True)
class ProcessStage:
    index: int
    span: _Span | None
    start: int
    prefix_end: int
    content_end: int
    end: int
    prefix: str
    body: str
    title: str
    mode: str  # cn / ar / whole


def _stage_identity(stage: ProcessStage) -> str:
    return stage.body.replace("\r\n", "\n").replace("\r", "\n").strip()


def process_stages(text: str) -> list[ProcessStage]:
    """Top-level 环节 for the explicit editor convention.

    Prefer line-start Chinese 一、二、… stages.  With no Chinese level one, use
    line-start Arabic 1. 2. 3. stages.  A wholly unnumbered non-empty process
    is one stage.  Child numbers (1./（1）) inside a Chinese stage stay part of
    that stage and never become separate selectable stages.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    spans = _split_spans(text)
    chinese = [
        span
        for span in spans
        if span.level == 1 and _has_chinese_number_text(span.number)
    ]
    mode = "cn"
    chosen = chinese
    if not chosen:
        arabic = [
            span
            for span in spans
            if span.level == 1 and span.number is not None and span.number.isdigit()
        ]
        if arabic:
            mode = "ar"
            chosen = arabic
    if not chosen:
        content_end = len(text.rstrip())
        if content_end <= 0 or not text[:content_end].strip():
            return []
        body = text[:content_end]
        title = next(
            (line.strip() for line in body.splitlines() if line.strip()), ""
        )
        return [
            ProcessStage(
                1,
                None,
                0,
                0,
                content_end,
                len(text),
                "",
                body,
                title,
                "whole",
            )
        ]
    stages: list[ProcessStage] = []
    for position, span in enumerate(chosen):
        end = chosen[position + 1].start if position + 1 < len(chosen) else len(text)
        segment = text[span.start : end]
        content_end = span.start + len(segment.rstrip())
        body = text[span.prefix_end : content_end]
        title = next(
            (line.strip() for line in body.splitlines() if line.strip()), ""
        )
        stages.append(
            ProcessStage(
                position + 1,
                span,
                span.start,
                span.prefix_end,
                content_end,
                end,
                span.prefix,
                body,
                title,
                mode,
            )
        )
    return stages


def parse_explicit_adapt_instruction(
    instruction: object,
) -> ExplicitAdaptInstruction | None:
    if not isinstance(instruction, str) or not instruction.strip():
        return None
    text = instruction.lstrip(" \t\u3000")
    match = _EXPLICIT_ADAPT_RE.match(text)
    if match is None:
        if text.startswith("【修改环节") or text.startswith("【新增环节"):
            raise DailyProcessContractError(
                "显式环节前缀格式不正确：请使用【修改环节:N】或【新增环节:N】"
            )
        return None
    operation = "replace" if match.group(1) == "修改" else "insert"
    index = int(match.group(2))
    requirement = text[match.end() :].strip()
    if requirement.startswith("【修改环节") or requirement.startswith("【新增环节"):
        raise DailyProcessContractError("一次只能显式选择一个环节")
    if operation == "replace" and index < 1:
        raise DailyProcessContractError("【修改环节:N】的 N 必须从 1 开始")
    return ExplicitAdaptInstruction(operation, index, requirement)


def resolve_explicit_adapt_target(
    process: str, explicit: ExplicitAdaptInstruction
) -> tuple[list[ProcessStage], ProcessStage | None]:
    """Return all stages and the replace target / insert anchor."""
    stages = process_stages(process)
    if not stages:
        raise DailyProcessContractError("活动过程为空，无法定位显式环节")
    if explicit.operation == "replace":
        if not 1 <= explicit.stage_index <= len(stages):
            raise DailyProcessContractError(
                f"【修改环节:{explicit.stage_index}】超出活动过程的一级环节数量"
            )
        return stages, stages[explicit.stage_index - 1]
    if not 0 <= explicit.stage_index <= len(stages):
        raise DailyProcessContractError(
            f"【新增环节:{explicit.stage_index}】超出可插入位置"
        )
    anchor = stages[explicit.stage_index - 1] if explicit.stage_index > 0 else None
    return stages, anchor


def explicit_adapt_wire_payload(
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    """Reduced provider payload: only the selected stage/anchor plus request.

    Other stages and the original baseline never leave this machine.
    """
    explicit = parse_explicit_adapt_instruction(payload.get("revision_instruction"))
    if explicit is None:
        return None
    process = payload.get("process_source")
    stages, target = resolve_explicit_adapt_target(str(process or ""), explicit)
    wire: dict[str, Any] = {
        "grade": payload.get("grade") or "middle",
        "revision_instruction": explicit.requirement,
        "explicit_stage": True,
        "stage_count": len(stages),
    }
    if explicit.operation == "replace":
        assert target is not None
        wire["operation"] = "replace"
        wire["step_index"] = explicit.stage_index
        wire["target_step"] = _stage_identity(target)
    else:
        wire["operation"] = "insert"
        wire["after_step_index"] = explicit.stage_index
        if target is not None:
            wire["anchor_step"] = target.title
        if explicit.stage_index < len(stages):
            # Do not send the next stage's title: it can contain a material or
            # answer that only belongs after this insertion point.  The anchor
            # plus a boolean is enough for stable placement.
            wire["has_next_stage"] = True
    return wire


_CN_STAGE_LINE_RE = re.compile(
    r"^[ \t\u3000]*[一二三四五六七八九十百]+[、)）]"
)


def _reject_extra_stage_numbers(text: str, mode: str) -> None:
    if mode != "cn":
        return
    for line in text.splitlines():
        if _CN_STAGE_LINE_RE.match(line):
            raise DailyProcessContractError(
                "显式修改只能返回一个一级环节，不能包含其他一级编号"
            )


def _normalize_explicit_role_markers(text: str) -> str:
    """Normalize preset role markers in explicit patch text only.

    Examples: ``幼（预设）：五片。`` → ``幼：五片。`` and
    ``教师(预设回答): 继续。`` → ``师： 继续。``.  Only a line-start role
    followed immediately by a preset parenthesis and a colon is changed; body
    text, indentation, newlines, teacher-action parentheses and natural
    language parentheses stay untouched.
    """

    def replace(match: re.Match[str]) -> str:
        indent, role = match.group(1), match.group(2)
        normalized = "师" if role in ("师", "教师") else "幼"
        return indent + normalized + "："

    return _EXPLICIT_ROLE_MARKER_RE.sub(replace, text)


def _explicit_body(text: str, newline: str, mode: str) -> str:
    body = _strip_leading_step_number(
        _normalize_explicit_role_markers(text).lstrip("\r\n \t\u3000")
    )
    if not body:
        raise DailyProcessContractError("显式环节补丁的 text 不能为空")
    _reject_extra_stage_numbers(body, mode)
    return _normalize_body_newlines(body, newline)


def validate_explicit_adapt_change(
    saved_process: str,
    candidate_process: str,
    explicit: ExplicitAdaptInstruction,
) -> None:
    """Exactly one whole top-level stage replaced or inserted."""
    saved = process_stages(saved_process)
    final = process_stages(candidate_process)
    if not saved or not final:
        raise DailyProcessContractError("活动过程结构无法安全识别，请交教师核对")
    if explicit.operation == "replace":
        if len(saved) != len(final):
            raise DailyProcessContractError("显式修改不得删除或新增其他环节")
        target = explicit.stage_index
        if not 1 <= target <= len(saved):
            raise DailyProcessContractError("【修改环节:N】超出活动过程的一级环节数量")
        if _stage_identity(final[target - 1]) == _stage_identity(saved[target - 1]):
            raise DailyProcessContractError("显式修改没有产生变化，请重试或检查要求")
        for index in range(len(saved)):
            if index == target - 1:
                continue
            if _stage_identity(saved[index]) != _stage_identity(final[index]):
                raise DailyProcessContractError("显式修改不得改动其他活动环节")
    else:
        if saved[0].mode == "whole":
            if len(saved) != 1:
                raise DailyProcessContractError("活动过程结构无法安全识别，请交教师核对")
            if explicit.stage_index not in (0, 1):
                raise DailyProcessContractError("【新增环节:N】超出可插入位置")
            core = saved_process.strip()
            if not core:
                raise DailyProcessContractError("教师已保存过程为空，无法新增环节")
            if explicit.stage_index == 0:
                position = candidate_process.rfind(core)
                if position < 0 or candidate_process[position:].strip() != core:
                    raise DailyProcessContractError("显式新增不得改动原有的无编号过程")
                new_body = candidate_process[:position].strip()
                final_steps = [
                    ProcessStep("1", new_body, new_body),
                    ProcessStep("2", core, core),
                ]
            else:
                position = candidate_process.find(core)
                if position < 0 or candidate_process[:position].strip():
                    raise DailyProcessContractError("显式新增不得改动原有的无编号过程")
                new_body = candidate_process[position + len(core) :].strip()
                final_steps = [
                    ProcessStep("1", core, core),
                    ProcessStep("2", new_body, new_body),
                ]
            if not new_body:
                raise DailyProcessContractError("显式新增的环节不能为空")
            validate_adapt_dependencies(
                [ProcessStep("1", core, core)], final_steps
            )
            return
        if len(final) != len(saved) + 1:
            raise DailyProcessContractError("显式新增必须且只能增加一个一级环节")
        anchor = explicit.stage_index
        if not 0 <= anchor <= len(saved):
            raise DailyProcessContractError("【新增环节:N】超出可插入位置")
        if not _stage_identity(final[anchor]).strip():
            raise DailyProcessContractError("显式新增的环节不能为空")
        for index in range(anchor):
            if _stage_identity(saved[index]) != _stage_identity(final[index]):
                raise DailyProcessContractError("显式新增不得改动前面的活动环节")
        for index in range(anchor, len(saved)):
            if _stage_identity(saved[index]) != _stage_identity(final[index + 1]):
                raise DailyProcessContractError("显式新增不得改动其他活动环节")
    saved_steps = [
        ProcessStep(str(stage.index), stage.body, stage.body) for stage in saved
    ]
    final_steps = [
        ProcessStep(str(stage.index), stage.body, stage.body) for stage in final
    ]
    validate_adapt_dependencies(saved_steps, final_steps)


def _expand_explicit_patch(
    candidate: dict[str, Any],
    saved_process: str,
    explicit: ExplicitAdaptInstruction,
) -> dict[str, str]:
    if set(candidate) - _PATCH_KEYS:
        raise DailyProcessContractError("年龄适配补丁包含额外字段")
    stages = process_stages(saved_process)
    if not stages:
        raise DailyProcessContractError("教师已保存过程为空，无法应用显式环节补丁")
    newline = _newline_for(saved_process)
    operation = candidate.get("operation")
    if operation != explicit.operation:
        raise DailyProcessContractError(
            "显式操作返回的 operation 与教师选择的修改/新增不一致"
        )
    if operation == "no_change":
        raise DailyProcessContractError("显式操作不得返回 no_change")
    if operation == "replace":
        if set(candidate) != {"operation", "step_index", "text"}:
            raise DailyProcessContractError("显式 replace 补丁字段不完整或包含额外字段")
        index = candidate.get("step_index")
        if index != explicit.stage_index:
            raise DailyProcessContractError("显式 replace 返回了不同的环节索引")
        if not 1 <= explicit.stage_index <= len(stages):
            raise DailyProcessContractError("replace 的 step_index 越界")
        text = candidate.get("text")
        if not isinstance(text, str) or not text.strip():
            raise DailyProcessContractError("显式 replace 的 text 不能为空")
        stage = stages[explicit.stage_index - 1]
        body = _explicit_body(text, newline, stage.mode)
        new_stage = (
            _replace_number(stage.prefix, stage.index) + body
            if stage.prefix
            else body
        )
        if stage.mode == "whole":
            leading = saved_process[
                : len(saved_process) - len(saved_process.lstrip())
            ]
            trailing = saved_process[len(saved_process.rstrip()) :]
            final = leading + new_stage + trailing
        else:
            gap = saved_process[stage.content_end : stage.end]
            final = (
                saved_process[: stage.start]
                + new_stage
                + gap
                + saved_process[stage.end :]
            )
    elif operation == "insert":
        if set(candidate) != {"operation", "after_step_index", "text"}:
            raise DailyProcessContractError("显式 insert 补丁字段不完整或包含额外字段")
        index = candidate.get("after_step_index")
        if index != explicit.stage_index:
            raise DailyProcessContractError("显式 insert 返回了不同的插入锚点")
        text = candidate.get("text")
        if not isinstance(text, str) or not text.strip():
            raise DailyProcessContractError("显式 insert 的 text 不能为空")
        body = _explicit_body(text, newline, stages[0].mode)
        if stages[0].mode == "whole":
            if explicit.stage_index == 0:
                final = body + newline + saved_process
            else:
                content_end = stages[0].content_end
                final = (
                    saved_process[:content_end]
                    + newline
                    + body
                    + saved_process[content_end:]
                )
        elif explicit.stage_index == 0:
            style = stages[0]
            new_stage = _replace_number(style.prefix, 1) + body
            renumber = [
                (stage.span, stage.index + 1)
                for stage in stages
                if stage.span is not None
            ]
            renamed = _apply_prefix_renumber(saved_process, renumber)
            final = new_stage + newline + renamed
        else:
            anchor = stages[explicit.stage_index - 1]
            style = anchor
            new_number = explicit.stage_index + 1
            new_stage = _replace_number(style.prefix, new_number) + body
            renumber = [
                (stage.span, stage.index + 1)
                for stage in stages[explicit.stage_index :]
                if stage.span is not None
            ]
            renamed = _apply_prefix_renumber(saved_process, renumber)
            insert_at = anchor.content_end
            final = (
                renamed[:insert_at] + newline + new_stage + renamed[insert_at:]
            )
    else:
        raise DailyProcessContractError("未知的显式环节 operation")
    validate_explicit_adapt_change(saved_process, final, explicit)
    return {"process": final}


def expand_adapt_stage_patch(
    candidate: Any,
    saved_process: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Expand a 2026-12-09 top-level-stage patch and keep its UI metadata.

    Returns ``(candidate, process_change)``.  A historical full-process
    ``{"process": ...}`` is returned unchanged with ``process_change=None`` so
    old candidates/generators remain readable.  New patches are exactly one of
    ``replace`` / ``insert`` / ``no_change``; the local expander copies every
    other stage byte-for-byte, renumbers only later stages, and the returned
    metadata contains only the actual operation and 1-based index.
    """
    if not isinstance(candidate, dict):
        raise DailyProcessContractError("年龄适配候选必须是 JSON 对象")
    if "operation" not in candidate:
        return candidate, None
    if set(candidate) - _PATCH_KEYS:
        raise DailyProcessContractError("年龄适配补丁包含额外字段")
    operation = candidate.get("operation")
    if operation not in ("replace", "insert", "no_change"):
        raise DailyProcessContractError("未知的年龄适配补丁 operation")
    if operation == "no_change":
        if set(candidate) != {"operation"}:
            raise DailyProcessContractError("no_change 不得携带索引或文字")
        return (
            {
                "process_change": {"operation": "no_change"},
                "group_activity": {"process": saved_process},
            },
            {"operation": "no_change"},
        )
    text = candidate.get("text")
    if not isinstance(text, str) or not text.strip():
        raise DailyProcessContractError("年龄适配补丁的 text 不能为空")
    if operation == "replace":
        index = candidate.get("step_index")
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 1
        ):
            raise DailyProcessContractError("replace 的 step_index 必须从 1 起")
        explicit = ExplicitAdaptInstruction("replace", index, "")
        change = {"operation": "replace", "step_index": index}
    else:
        index = candidate.get("after_step_index")
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 0
        ):
            raise DailyProcessContractError(
                "insert 的 after_step_index 必须从 0 起"
            )
        explicit = ExplicitAdaptInstruction("insert", index, "")
        change = {"operation": "insert", "after_step_index": index}
    # Raise the existing safe bounds error before the expander indexes stages.
    stages, target = resolve_explicit_adapt_target(saved_process, explicit)
    if operation == "replace":
        assert target is not None
        body = _explicit_body(text, _newline_for(saved_process), target.mode)
        if body.strip() == _stage_identity(target).strip():
            # The model returned the same second/other stage text.  This is a
            # semantic no-change, not a red replacement; the UI must not mark
            # unchanged content.
            return (
                {
                    "process_change": {"operation": "no_change"},
                    "group_activity": {"process": saved_process},
                },
                {"operation": "no_change"},
            )
    final = _expand_explicit_patch(candidate, saved_process, explicit)
    return (
        {
            "process_change": change,
            "group_activity": {"process": final["process"]},
        },
        change,
    )


def expand_adapt_patch(
    candidate: Any,
    saved_process: str,
    baseline_process: str | None = None,
    revision_instruction: str | ExplicitAdaptInstruction | None = None,
) -> dict[str, str]:
    """Expand the local one-step adapt patch into the existing ``{process}``.

    A historical/full ``{"process": ...}`` candidate is returned unchanged.  The
    new provider protocol is exactly one of ``replace`` / ``insert`` /
    ``no_change`` with no extra keys; all other source steps are copied from the
    teacher's saved process, then the existing one-step validator is applied.

    When the teacher used the explicit ``【修改环节:N】`` / ``【新增环节:N】``
    convention, the patch is a whole top-level 环节: the other stages are
    rebuilt byte-for-byte from the saved process and only the selected stage is
    replaced or inserted.  A no_change or a different index is a failure, never
    a successful rewrite.
    """
    explicit = (
        revision_instruction
        if isinstance(revision_instruction, ExplicitAdaptInstruction)
        else parse_explicit_adapt_instruction(revision_instruction)
    )
    if explicit is not None:
        if not isinstance(candidate, dict):
            raise DailyProcessContractError("年龄适配候选必须是 JSON 对象")
        return _expand_explicit_patch(candidate, saved_process, explicit)
    if not isinstance(candidate, dict):
        raise DailyProcessContractError("年龄适配候选必须是 JSON 对象")
    if "operation" not in candidate:
        return candidate  # old full-process protocol remains readable
    if set(candidate) - _PATCH_KEYS:
        raise DailyProcessContractError("年龄适配补丁包含额外字段")
    operation = candidate.get("operation")
    spans = _split_spans(saved_process)
    if not spans:
        raise DailyProcessContractError("教师已保存过程为空，无法应用年龄适配补丁")
    if operation == "no_change":
        if set(candidate) != {"operation"}:
            raise DailyProcessContractError("no_change 不得携带索引或文字")
        return {"process": saved_process}
    if operation == "replace":
        if set(candidate) != {"operation", "step_index", "text"}:
            raise DailyProcessContractError("replace 补丁字段不完整或包含额外字段")
        index = candidate.get("step_index")
        text = candidate.get("text")
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 1
            or index > len(spans)
        ):
            raise DailyProcessContractError("replace 的 step_index 越界")
        if not isinstance(text, str) or not text.strip():
            raise DailyProcessContractError("replace 的 text 不能为空")
        body = _strip_leading_step_number(text)
        if not body:
            raise DailyProcessContractError("replace 的 text 不能为空")
        _reject_embedded_step_numbers(body)
        body = _normalize_body_newlines(body, _newline_for(saved_process))
        span = spans[index - 1]
        # Splice only this step's body.  Its original prefix, following blank
        # lines, CRLF and every other line remain byte-for-byte untouched.
        replacement = saved_process[span.start : span.prefix_end] + body
        final = (
            saved_process[: span.start]
            + replacement
            + saved_process[span.content_end :]
        )
    elif operation == "insert":
        if set(candidate) != {"operation", "after_step_index", "text"}:
            raise DailyProcessContractError("insert 补丁字段不完整或包含额外字段")
        index = candidate.get("after_step_index")
        text = candidate.get("text")
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 0
            or index > len(spans)
        ):
            raise DailyProcessContractError("insert 的 after_step_index 越界")
        if not isinstance(text, str) or not text.strip():
            raise DailyProcessContractError("insert 的 text 不能为空")
        body = _strip_leading_step_number(text)
        if not body:
            raise DailyProcessContractError("insert 的 text 不能为空")
        _reject_embedded_step_numbers(body)
        newline = _newline_for(saved_process)
        body = _normalize_body_newlines(body, newline)
        numbered = [span for span in spans if span.level > 0]
        if not numbered:
            style = _Span(0, 0, 0, 0, "1. ", "", "1", 1)
        elif index == 0:
            style = numbered[0]
        else:
            style = spans[index - 1]
            if style.level == 0:
                style = next(
                    (span for span in spans[index:] if span.level > 0),
                    numbered[0],
                )
        if index == 0:
            insert_at = spans[0].start
            new_number = 1
            renumber = [
                (span, 2 + offset)
                for offset, span in enumerate(
                    span for span in spans if span.level == style.level
                )
            ]
            final = (
                saved_process[:insert_at]
                + _replace_number(style.prefix, new_number)
                + body
                + newline
                + _apply_prefix_renumber(saved_process, renumber)[insert_at:]
            )
        else:
            anchor_index = index - 1
            anchor = spans[anchor_index]
            if anchor.level == 1:
                group_end = anchor_index
                while (
                    group_end + 1 < len(spans)
                    and spans[group_end + 1].level > anchor.level
                ):
                    group_end += 1
                insert_span = spans[group_end]
                new_number = _number_value(anchor.number) + 1
                renumber = []
                shift = 1
                for span in spans[group_end + 1 :]:
                    if span.level == 1:
                        renumber.append((span, _number_value(span.number) + shift))
            elif anchor.level == 2:
                insert_span = anchor
                new_number = _number_value(anchor.number) + 1
                renumber = []
                shift = 1
                for span in spans[anchor_index + 1 :]:
                    if span.level != 2:
                        break
                    renumber.append((span, _number_value(span.number) + shift))
            else:
                insert_span = anchor
                new_number = 1
                renumber = [
                    (span, 2 + offset)
                    for offset, span in enumerate(
                        span for span in spans[anchor_index + 1 :]
                        if span.level == style.level
                    )
                ]
            insert_at = insert_span.content_end
            text_after_renumber = _apply_prefix_renumber(saved_process, renumber)
            final = (
                text_after_renumber[:insert_at]
                + newline
                + _replace_number(style.prefix, new_number)
                + body
                + text_after_renumber[insert_at:]
            )
    else:
        raise DailyProcessContractError("未知的年龄适配补丁 operation")
    if baseline_process:
        validate_adapt_change(baseline_process, saved_process, final)
    return {"process": final}


def _strip_known_word_bullets(text: str) -> str:
    """Remove only the known Word bullet glyphs when they decorate a line start."""
    return _WORD_BULLET_RE.sub("", text)


def _strip_word_section_decorations(text: str) -> str:
    """Remove known Word/section glyphs for heading and tail detection."""
    return _WORD_SECTION_DECORATION_RE.sub("", text)


def _word_is_publication_line(line: str) -> bool:
    content = _strip_word_section_decorations(line).strip()
    if not content:
        return False
    if _WORD_COPYRIGHT_STRONG_RE.search(content):
        return True
    if re.search(r"[。！？!?]", content) is not None:
        return False
    leading = len(line) - len(line.lstrip(" \t\u3000"))
    if leading >= 2:
        return True
    return len(_WORD_PUBLICATION_RE.findall(content)) >= 2


def _word_preamble_fields(preamble: list[str]) -> tuple[str, str, list[str]] | None:
    """Separate a short title/metadata from a copyright/publication preamble.

    A copied Word lesson may start with a copyright notice and a right-aligned
    publisher/fund signature before the short lesson title.  Such lines are
    dropped from the extracted fields (the raw lesson is never modified) only
    when the leading block contains a clear copyright marker.  Without that
    marker the old one/two-line preamble protection still refuses extraction.
    """
    lines = [line for line in preamble if line.strip()]
    if not lines:
        return None
    metadata = ""
    prefix: list[str] = []
    while lines:
        if not metadata and _word_is_metadata(
            _strip_word_section_decorations(lines[-1]).strip()
        ):
            metadata = lines.pop()
            continue
        if _word_is_publication_line(lines[-1]):
            prefix.append(lines.pop())
            continue
        break
    if not lines:
        return None
    theme_line = lines.pop()
    theme = _strip_word_section_decorations(theme_line).lstrip("\ufeff").strip()
    if not theme or len(theme.encode("utf-8")) > 256:
        return None
    if _WORD_COPYRIGHT_STRONG_RE.search(theme) or _WORD_PUBLICATION_RE.search(theme):
        return None
    prefix.extend(lines)
    if prefix and not any(
        _WORD_COPYRIGHT_STRONG_RE.search(line) for line in prefix
    ):
        return None
    return theme, metadata, prefix


def _split_direct_speech_answer(body: str) -> tuple[str, str] | None:
    """Split direct teacher speech + a trailing full-width child answer.

    Only a question (？/? before the parenthesis) or an explicit answer marker
    (幼儿：/回答：/预设回答：…) is accepted.  Teacher actions, parenthetical
    notes such as （幼儿根据经验交流。） and annotations with a colon stay in
    the 师： line, so no child answer is invented and no note text is dropped.
    """
    match = re.match(
        r"^(?P<question>.+?)[（(](?P<answer>[^（）()]{1,40})[）)]\s*$",
        body,
    )
    if match is None:
        return None
    question = match.group("question").strip()
    answer = match.group("answer").strip()
    if not question or not answer:
        return None
    # A role word without a colon or an explicit 回答 marker is a description
    # of the children ("幼儿边看边说"), not their spoken answer.
    if re.match(
        r"^(?:幼儿|孩子|小朋友|幼)(?![ \t\u3000]*(?:回答|[:：]))", answer
    ):
        return None
    marker = _WORD_ANSWER_PREFIX_RE.match(answer)
    if marker is not None:
        answer = answer[marker.end() :].strip()
        if not answer:
            return None
    elif re.search(r"[:：]", answer) is not None:
        # An unlabelled note with a colon (丰富词汇：… / 小结：…) is teacher
        # annotation, not a child answer.
        return None
    if _WORD_NON_ANSWER_MARKER_RE.search(answer) is not None:
        return None
    if marker is None and re.search(
        r"(?:[？?]|(?:吗|呢|什么|怎么|哪|几|多少|是不是|有没有)[ \t\u3000]*$)",
        question,
    ) is None:
        return None
    return question, answer


def _format_word_process(lines: list[str]) -> str:
    """Turn Word top-level bullets into Chinese stages and normalise dialogue.

    U+F06C at a line start is the real top-level stage marker in a copied Word
    process; U+F0D8 is a nested suggestion.  When the process already uses
    Chinese 一、二、…, the bullets stay decoration and are removed.  A line
    beginning with “——” is direct teacher speech (it may contain two or three
    questions and one trailing full-width child answer); it becomes a separate
    师： line, with 幼： only when the trailing parenthesis is clearly an answer.
    A “小结：” line stays its own line.  No new teaching facts are added.
    """
    text = "".join(lines)
    stage_view = _strip_known_word_bullets(text)
    has_chinese_stage = (
        re.search(
            r"^[ \t\u3000]*[一二三四五六七八九十百]+[、)）]",
            stage_view,
            re.MULTILINE,
        )
        is not None
    )
    if has_chinese_stage:
        text = _WORD_TOP_BULLET_RE.sub("", text)
    else:
        counter = 0

        def replace_stage(match: re.Match[str]) -> str:
            nonlocal counter
            counter += 1
            return _chinese_number(counter) + "、"

        text = _WORD_TOP_BULLET_RE.sub(replace_stage, text)
    text = _WORD_SUB_BULLET_RE.sub("", text)
    text = _strip_known_word_bullets(text)
    # Ordinary Word list symbols (● / ◆ / …) are decoration here too.
    text = _WORD_SECTION_DECORATION_RE.sub("", text)
    # A copied line may contain "师：… 幼：…" or "… 小结：…" in one paragraph;
    # the required output puts each speaker/summary on its own line.
    text = re.sub(
        r"[ \t\u3000]+(?=(?:师|教师|幼|幼儿|小结)[ \t\u3000]*[:：])",
        "\n",
        text,
    )
    output: list[str] = []
    for line in text.split("\n"):
        content = line.strip()
        if not content:
            output.append("")
            continue
        question = _WORD_QUESTION_LABEL_RE.match(content)
        if question is not None:
            label = content[: question.start("body")]
            body = question.group("body").strip()
            answer = _WORD_QUESTION_ANSWER_RE.match(body)
            if (
                answer is not None
                and any(marker in label for marker in ("预设回答", "预设回应", "回答"))
            ):
                spoken = answer.group("question").strip()
                reply = _WORD_PRESET_ANSWER_PREFIX_RE.sub(
                    "", answer.group("answer").strip()
                )
                if spoken and reply:
                    output.extend(["师：" + spoken, "幼：" + reply])
                    continue
            output.append("师：" + body if body else "师：")
            continue
        direct = _WORD_DIRECT_SPEECH_RE.match(content)
        if direct is not None:
            body = direct.group("body").strip()
            if not body:
                continue
            if _WORD_DIRECT_NON_SPEECH_RE.match(body) is None:
                speech = _TEXTBOOK_SPEECH_LABEL_RE.match(body)
                if speech is not None:
                    output.extend(
                        _textbook_speech_lines(
                            _textbook_speech_role(speech.group("label")),
                            body[speech.end() :],
                        )
                    )
                    continue
                split = _split_direct_speech_answer(body)
                if split is not None:
                    output.extend(["师：" + split[0], "幼：" + split[1]])
                    continue
                output.append("师：" + body)
                continue
            content = body
        role = _WORD_ROLE_LABEL_RE.match(content)
        if role is not None:
            name = role.group(1)
            normalized = (
                "师"
                if name in ("师", "教师")
                else "幼"
                if name in ("幼", "幼儿", "小朋友", "孩子")
                else "师幼"
            )
            output.append(normalized + "：" + content[role.end() :].strip())
            continue
        output.append(content)
    return "\n".join(output).strip()


def _word_process_top_bullets_are_stages(raw_lesson: str) -> bool:
    """True when 活动过程 uses U+F06C top-level bullets instead of 一、/1."""
    if not isinstance(raw_lesson, str):
        return False
    text, _newline = _normalize_word_newlines(raw_lesson)
    in_process = False
    has_bullet = False
    for line in text.split("\n"):
        content = _strip_word_section_decorations(line).strip()
        heading = _WORD_HEADING_RE.match(content)
        if heading is not None:
            if heading[1] == "活动过程":
                in_process = True
                continue
            if in_process:
                break
            continue
        if not in_process:
            continue
        if _WORD_POST_PROCESS_SECTION_RE.match(content) is not None:
            break
        if (
            re.match(r"^[ \t\u3000]*[一二三四五六七八九十百]+[、)）]", line)
            is not None
        ):
            return False
        if _WORD_TOP_BULLET_RE.match(line) is not None:
            has_bullet = True
    return has_bullet


def _word_process_section_text(raw_lesson: str) -> str:
    """The raw 活动过程 section only, excluding preamble and tail sections."""
    if not isinstance(raw_lesson, str):
        return ""
    textbook = _parse_textbook_lesson(raw_lesson)
    if textbook.looks:
        return textbook.process_text
    text, _newline = _normalize_word_newlines(raw_lesson)
    lines = text.splitlines(keepends=True)
    found = _word_split_headings(lines)
    if found is None:
        return ""
    headings, extra_index = found
    process_position = next(
        (
            position
            for position, (_index, label) in enumerate(headings)
            if label == "活动过程"
        ),
        None,
    )
    if process_position is None:
        return ""
    start = headings[process_position][0] + 1
    if process_position + 1 < len(headings):
        end = headings[process_position + 1][0]
    else:
        end = len(lines)
    if extra_index is not None and extra_index > start:
        end = min(end, extra_index)
    return "".join(lines[start:end])


def source_stage_outline(raw_lesson: str) -> list[str] | None:
    """A conservative, read-only outline of clearly recognizable top stages.

    Only same-level Word top bullets (U+F06C) or Chinese 一、二、 headings inside
    the 活动过程 section are used.  Nested bullets, sentence dashes, dialogue and
    post-lesson sections are never promoted to stages.  A tail label between
    same-level stages is treated as an in-stage note only when the Chinese
    numbering continues afterwards; otherwise the outline is withheld.
    ``None`` means the source does not expose a reliable outline; the model
    still generates from the full original text and no candidate is rejected.
    """
    if not isinstance(raw_lesson, str) or not raw_lesson.strip():
        return None
    full_text, _newline = _normalize_word_newlines(raw_lesson)
    lines = full_text.split("\n")
    start = None
    for index, line in enumerate(lines):
        content = _strip_word_section_decorations(line).strip()
        if re.match(
            r"^活动过程[ \t\u3000]*[:：]?[ \t\u3000]*$", content
        ):
            start = index + 1
            break
    if start is None:
        process = _word_process_section_text(raw_lesson)
        if not isinstance(process, str) or not process.strip():
            return None
        text, _newline = _normalize_word_newlines(process)
        lines = text.split("\n")
    else:
        lines = lines[start:]
    items: list[dict[str, object]] = []
    word_tail_seen = False
    for line in lines:
        content = _strip_word_section_decorations(line).strip()
        if not content:
            continue
        if _WORD_TOP_BULLET_RE.match(line) is not None:
            if word_tail_seen:
                # A Word bullet after a post-lesson tail heading belongs to the
                # appendix/advice section, not the classroom process.
                break
            title = _WORD_TOP_BULLET_RE.sub("", line, count=1).strip()
            title = _strip_word_section_decorations(title).strip()
            if title:
                items.append(
                    {"kind": "word", "title": title[:80], "number": None}
                )
            continue
        if _OUTLINE_TAIL_RE.match(content) is not None:
            items.append({"kind": "tail", "title": content[:80]})
            word_tail_seen = True
            continue
        match = re.match(
            r"^[ \t\u3000]*([一二三四五六七八九十百]+)[、)）][ \t\u3000]*(.+)$",
            line,
        )
        if match is not None:
            title = match.group(2).strip()
            if title:
                items.append(
                    {
                        "kind": "cn",
                        "title": title[:80],
                        "number": match.group(1),
                    }
                )
    stages = [item for item in items if item["kind"] in ("cn", "word")]
    if len(stages) < 2:
        return None
    styles = {item["kind"] for item in stages}
    if len(styles) != 1:
        return None
    if len(stages) > 64:
        # The auxiliary outline has a bounded payload capacity; withhold it
        # rather than making an otherwise valid full lesson input too large.
        return None
    tail_positions = [
        position for position, item in enumerate(items) if item["kind"] == "tail"
    ]
    last_stage_position = max(
        position
        for position, item in enumerate(items)
        if item["kind"] in ("cn", "word")
    )
    if any(position < last_stage_position for position in tail_positions):
        if styles != {"cn"}:
            return None
        # Chinese numbering must continue across an in-stage note, otherwise
        # the outline is ambiguous and is withheld.
        numbers = [int(_number_value(item["number"])) for item in stages]
        if any(
            right != left + 1
            for left, right in zip(numbers, numbers[1:])
        ):
            return None
    return [str(item["title"]) for item in stages]


def split_classroom_scope(raw_lesson: str) -> tuple[str, str] | None:
    """Separate the clearly bounded classroom body from a post-lesson tail.

    Returns ``(classroom_text, post_lesson_text)`` only when the source has an
    explicit 活动过程 heading and the same-level stage structure is reliable.
    A tail label between stages is kept inside the body only when Chinese
    numbering continues afterwards; otherwise the split is withheld.
    """
    if not isinstance(raw_lesson, str) or not raw_lesson.strip():
        return None
    text, _newline = _normalize_word_newlines(raw_lesson)
    lines = text.split("\n")
    start = None
    for index, line in enumerate(lines):
        content = _strip_word_section_decorations(line).strip()
        if re.match(
            r"^活动过程[ \t\u3000]*[:：]?[ \t\u3000]*$", content
        ):
            start = index + 1
            break
    if start is None:
        return None
    items: list[dict[str, object]] = []
    word_tail_seen = False
    for index in range(start, len(lines)):
        line = lines[index]
        content = _strip_word_section_decorations(line).strip()
        if not content:
            continue
        if _WORD_TOP_BULLET_RE.match(line) is not None:
            title = _WORD_TOP_BULLET_RE.sub("", line, count=1).strip()
            title = _strip_word_section_decorations(title).strip()
            if not title:
                continue
            if _OUTLINE_TAIL_RE.match(title) is not None:
                items.append(
                    {"kind": "tail", "index": index, "title": title[:80]}
                )
                word_tail_seen = True
                break
            if word_tail_seen:
                break
            items.append(
                {"kind": "word", "index": index, "title": title[:80], "number": None}
            )
            continue
        if _OUTLINE_TAIL_RE.match(content) is not None:
            items.append(
                {"kind": "tail", "index": index, "title": content[:80]}
            )
            word_tail_seen = True
            continue
        match = re.match(
            r"^[ \t\u3000]*([一二三四五六七八九十百]+)[、)）][ \t\u3000]*(.+)$",
            line,
        )
        if match is not None:
            title = match.group(2).strip()
            if title:
                items.append(
                    {
                        "kind": "cn",
                        "index": index,
                        "title": title[:80],
                        "number": match.group(1),
                    }
                )
    stages = [item for item in items if item["kind"] in ("cn", "word")]
    if len(stages) < 2 or len(stages) > 64:
        return None
    styles = {item["kind"] for item in stages}
    if len(styles) != 1:
        return None
    last_stage = stages[-1]
    tails_before_last = [
        item
        for item in items
        if item["kind"] == "tail" and int(item["index"]) < int(last_stage["index"])
    ]
    if tails_before_last:
        if styles != {"cn"}:
            return None
        numbers = [int(_number_value(item["number"])) for item in stages]
        if any(right != left + 1 for left, right in zip(numbers, numbers[1:])):
            return None
    boundary = next(
        (
            int(item["index"])
            for item in items
            if item["kind"] == "tail"
            and int(item["index"]) > int(last_stage["index"])
        ),
        None,
    )
    classroom = "\n".join(lines[start : boundary if boundary is not None else len(lines)])
    post = (
        "\n".join(lines[boundary:]) if boundary is not None else ""
    )
    if not classroom.strip():
        return None
    return classroom, post


def _word_section_text(lines: list[str]) -> str:
    return _strip_known_word_bullets("".join(lines)).strip()


def _word_is_metadata(line: str) -> bool:
    text = line.strip()
    if not text or re.search(r"[0-9０-９:：。！？!?；;]", text):
        return False
    parts = [part for part in _WORD_METADATA_SEPARATOR_RE.split(text) if part]
    if not parts:
        return False
    grades = 0
    domains = 0
    for part in parts:
        if part in _WORD_GRADE_TOKENS:
            grades += 1
            continue
        if part in _WORD_DOMAIN_TOKENS:
            domains += 1
            continue
        # "中班美术" without a space is still one grade + one domain.
        matched = False
        for grade in _WORD_GRADE_TOKENS:
            if part.startswith(grade):
                tail = part[len(grade) :]
                if tail in _WORD_DOMAIN_TOKENS:
                    grades += 1
                    domains += 1
                    matched = True
                    break
        if matched:
            continue
        return False
    return grades == 1 or (grades == 0 and domains >= 2)


def _normalize_word_newlines(raw_lesson: str) -> tuple[str, str]:
    newline = "\r\n" if "\r\n" in raw_lesson else "\n"
    text = raw_lesson.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\v\f\u0085\u2028\u2029]", "\n", text)
    text = text.lstrip("\ufeff")
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    # A hard line break sometimes lands just before punctuation.  The
    # punctuation belongs to the preceding sentence, not to a new process
    # line; joining it keeps stage sentences and 1./师/幼/小结 boundaries
    # meaningful.
    merged: list[str] = []
    for line in text.split("\n"):
        if merged and _WORD_LEADING_PUNCT_RE.match(line):
            merged[-1] = merged[-1].rstrip() + line.lstrip(" \t\u3000")
        else:
            merged.append(line)
    return "\n".join(merged), newline


@dataclass(frozen=True)
class _TextbookParse:
    """Result of the numbered textbook layout check.

    ``looks`` is True whenever the source contains the textbook title marker or
    the complete bare-heading set.  In that case ``fields`` is either the six
    source-bound fields or None for an ambiguous/multi-lesson source; callers
    must not fall back to a looser extractor.
    """

    looks: bool = False
    fields: dict[str, str] | None = None
    process_text: str = ""
    boundary_text: str = ""


def _textbook_titles(lines: list[str]) -> list[tuple[int, str]]:
    titles: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        content = _strip_word_section_decorations(line).strip()
        match = _TEXTBOOK_TITLE_RE.match(content)
        if match is not None:
            titles.append((index, match.group("theme").strip()))
    return titles


def _textbook_headings(lines: list[str]) -> list[tuple[int, str]]:
    headings: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        content = _strip_word_section_decorations(line).strip()
        match = _TEXTBOOK_SECTION_RE.match(content)
        if match is not None:
            label = match.group(1)
            if label == "重难点":
                label = "重难点分析"
            elif label == "活动建议":
                label = "建议"
            headings.append((index, label))
    return headings


def _has_formal_lesson_headings(lines: list[str]) -> bool:
    """True when an older Word/colon lesson heading is present.

    A Word lesson whose theme happens to be “基本活动1　…” must still be read
    by the existing Word extractor, not rejected as an ambiguous textbook.
    """
    for line in lines:
        content = _strip_word_section_decorations(line).strip()
        if (
            _WORD_HEADING_RE.match(content) is not None
            or _WORD_HEADING_PREFIX_RE.match(content) is not None
            or _LABELED_SPLIT_RE.match(line) is not None
        ):
            return True
    return False


def _textbook_section(lines: list[str], start: int, end: int) -> str:
    """Verbatim content lines between two heading line indexes."""
    content = [line.rstrip() for line in lines[start + 1 : end]]
    while content and not content[0].strip():
        content.pop(0)
    while content and not content[-1].strip():
        content.pop()
    return "\n".join(content)


def _textbook_bullet_view(text: str) -> str:
    """Remove only line-start decoration (●/Word bullets) for comparison."""
    return _WORD_SECTION_DECORATION_RE.sub("", _strip_known_word_bullets(text))


def _textbook_points(text: str) -> tuple[str, str] | None:
    """Parse 重点/难点 values, including empty labels and ● lines.

    The textbook sometimes writes "1．重点：" and puts one or more ● items on
    the following lines.  A missing 重点 or 难点 is legitimate (the existing
    missing-field contract applies), and a combined "重难点：" line is kept as
    the key field without inventing a split.  Repeated labels, a bullet before
    any label, or a second unrecognised section stay ambiguous and return None.
    """
    values: dict[str, list[str]] = {"重点": [], "难点": []}
    seen: list[str] = []
    current: list[str] | None = None
    combined = False
    unlabeled: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        content = _strip_word_section_decorations(line).strip()
        if not content:
            continue
        combined_match = _TEXTBOOK_COMBINED_POINT_RE.match(content)
        if combined_match is not None:
            if seen:
                return None
            combined = True
            seen.append("重点")
            current = values["重点"]
            inline = combined_match.group("value").strip()
            if inline:
                current.append(inline)
            continue
        match = _TEXTBOOK_POINT_RE.match(content)
        if match is not None:
            if combined:
                return None
            label = match.group("label")
            if label in seen:
                return None
            if label == "难点" and seen and "重点" not in seen:
                return None
            seen.append(label)
            current = values[label]
            inline = match.group("value").strip()
            if inline:
                current.append(inline)
            continue
        decoration = _WORD_SECTION_DECORATION_RE.match(line)
        if decoration is not None:
            body = line[decoration.end() :].strip()
            if not body:
                continue
            if current is not None:
                current.append(body)
            else:
                unlabeled.append(body)
            continue
        if current is not None:
            # A wrapped continuation line belongs to the current point.
            current.append(content)
            continue
        unlabeled.append(content)
    if seen:
        if unlabeled:
            return None
        if seen not in (["重点"], ["难点"], ["重点", "难点"]):
            return None
        return "\n".join(values["重点"]), "\n".join(values["难点"])
    # An unlabelled 重难点 block follows the existing Word template contract:
    # one line is the key, two lines are key and difficult.
    if len(unlabeled) == 1:
        return unlabeled[0], ""
    if len(unlabeled) == 2:
        return unlabeled[0], unlabeled[1]
    if not unlabeled:
        return "", ""
    return None


def _textbook_speech_role(label: str) -> str:
    if label in _TEXTBOOK_CHILD_LABELS:
        return "幼"
    if label == "师幼":
        return "师幼"
    return "师"


def _textbook_speech_lines(role: str, body: str) -> list[str]:
    body = body.strip()
    if not body:
        return []
    if role == "师":
        split = _split_direct_speech_answer(body)
        if split is not None:
            return ["师：" + split[0], "幼：" + split[1]]
    return [role + "：" + body]


def _format_textbook_process(process: str) -> str:
    """Normalize the textbook's bullets/labels without changing any wording.

    Full-width Arabic stage numbers become the Chinese 一、二、… convention used
    by the editor (only when the source has no Chinese stages yet).  ●提问 /
    ——教师 lines become 师： lines and child labels become 幼：.  Other ● lines
    stay concrete operation steps.  Every spoken word, material and number is
    copied; parenthetical answers are only split when the existing direct-speech
    rule can do so without inventing content.
    """
    lines = process.split("\n")
    has_chinese_stage = any(
        re.match(r"^[ \t\u3000]*[一二三四五六七八九十百]+[、)）]", line)
        is not None
        for line in lines
    )
    output: list[str] = []
    for line in lines:
        content = line.strip()
        if not content:
            output.append("")
            continue
        if not has_chinese_stage:
            stage = _TEXTBOOK_STAGE_RE.match(content)
            if (
                stage is not None
                and stage.group("body").strip()
                and re.match(r"^[0-9０-９]", stage.group("body").lstrip())
                is None
            ):
                number_text = stage.group("number")
                number = (
                    1
                    if number_text in ("L", "l", "T", "t", "Ｌ")
                    else int(number_text)
                )
                output.append(
                    _chinese_number(number)
                    + "、"
                    + stage.group("body").strip()
                )
                continue
        bullet = _TEXTBOOK_BULLET_RE.match(content)
        if bullet is not None:
            body = content[bullet.end() :].strip()
            if not body:
                continue
            speech = _TEXTBOOK_SPEECH_LABEL_RE.match(body)
            if speech is not None:
                output.extend(
                    _textbook_speech_lines(
                        _textbook_speech_role(speech.group("label")),
                        body[speech.end() :],
                    )
                )
                continue
            output.append("●" + body)
            continue
        dash = _TEXTBOOK_DASH_RE.match(content)
        if dash is not None:
            body = content[dash.end() :].strip()
            if not body:
                continue
            if _WORD_DIRECT_NON_SPEECH_RE.match(body) is None:
                speech = _TEXTBOOK_SPEECH_LABEL_RE.match(body)
                if speech is not None:
                    output.extend(
                        _textbook_speech_lines(
                            _textbook_speech_role(speech.group("label")),
                            body[speech.end() :],
                        )
                    )
                    continue
                output.extend(_textbook_speech_lines("师", body))
                continue
            output.append(body)
            continue
        speech = _TEXTBOOK_SPEECH_LABEL_RE.match(content)
        if speech is not None:
            output.extend(
                _textbook_speech_lines(
                    _textbook_speech_role(speech.group("label")),
                    content[speech.end() :],
                )
            )
            continue
        output.append(content)
    while output and not output[0].strip():
        output.pop(0)
    while output and not output[-1].strip():
        output.pop()
    return "\n".join(output)


def _parse_textbook_lesson(raw_lesson: str) -> _TextbookParse:
    """Parse the numbered textbook lesson or report why it is not safe."""
    if not isinstance(raw_lesson, str) or not raw_lesson.strip():
        return _TextbookParse(False)
    text, newline = _normalize_word_newlines(raw_lesson)
    lines = text.split("\n")
    titles = _textbook_titles(lines)
    headings = _textbook_headings(lines)
    labels = [label for _index, label in headings]
    bare_complete = all(
        label in labels for label in ("目标", "准备", "重难点分析", "过程")
    ) and len(labels) >= 4
    looks = bare_complete or (
        bool(titles) and not _has_formal_lesson_headings(lines)
    )
    if not looks:
        return _TextbookParse(False)
    if len(titles) != 1:
        return _TextbookParse(True)
    title_index, theme = titles[0]
    if not theme or len(theme.encode("utf-8")) > 256:
        return _TextbookParse(True)
    advice_index = next(
        (index for index, label in headings if label == "建议"), None
    )
    if advice_index is not None:
        tail_labels = {
            label for index, label in headings if index > advice_index
        }
        if tail_labels & {"目标", "准备", "重难点分析"}:
            return _TextbookParse(True)
        main_headings = [
            (index, label)
            for index, label in headings
            if index <= advice_index
        ]
    else:
        main_headings = list(headings)
    positions: dict[str, int] = {}
    for index, label in main_headings:
        # A second full section set before the 建议 tail is a fused second
        # lesson/process, not a reliable single result.  Headings after 建议
        # were already filtered as tail.
        if label in positions:
            return _TextbookParse(True)
        positions[label] = index
    # The 重难点分析 section itself is optional; one of its two fields may also
    # be absent.  The existing missing-field contract applies to both cases.
    if "过程" not in positions:
        return _TextbookParse(True)
    inline_target = ""
    if "目标" not in positions:
        # Narrow recovery for one lesson whose first objective is glued to the
        # 目标 heading ("目标知道…").  It is accepted only with an explicit
        # title and a single candidate before the ordered 准备/过程 sections.
        if "准备" not in positions:
            return _TextbookParse(True)
        candidates: list[tuple[int, str]] = []
        prepare_index = positions["准备"]
        for index, line in enumerate(lines):
            if index <= title_index or index >= prepare_index:
                continue
            content = _strip_word_section_decorations(line).strip()
            match = _TEXTBOOK_INLINE_TARGET_RE.match(content)
            if match is not None:
                candidates.append((index, match.group("inline").strip()))
        if len(candidates) != 1:
            return _TextbookParse(True)
        positions["目标"] = candidates[0][0]
        inline_target = candidates[0][1]
    inferred_prepare = False
    if "准备" not in positions:
        # A handful of rows omitted only the 准备 heading but kept clear
        # 经验准备 / 物质准备 / 材料准备 items.  Recover the boundary only from
        # those unmistakable labels, never from arbitrary prose.
        points_index_for_search = positions.get("重难点分析")
        search_end = (
            points_index_for_search
            if points_index_for_search is not None
            else positions["过程"]
        )
        prep_candidates = [
            index
            for index in range(positions["目标"] + 1, search_end)
            if _TEXTBOOK_PREP_START_RE.match(
                _strip_word_section_decorations(lines[index]).strip()
            )
            is not None
        ]
        if not prep_candidates:
            return _TextbookParse(True)
        positions["准备"] = prep_candidates[0]
        inferred_prepare = True
    if title_index >= positions["目标"]:
        return _TextbookParse(True)
    order = [positions[label] for label in _TEXTBOOK_ORDER if label in positions]
    if order != sorted(order):
        return _TextbookParse(True)
    if "建议" in positions:
        process_end = positions["建议"]
        boundary_start: int | None = positions["建议"]
    else:
        process_end = len(lines)
        boundary_start = None
        for index in range(positions["过程"] + 1, len(lines)):
            content = _strip_word_section_decorations(lines[index]).strip()
            if _TEXTBOOK_BOUNDARY_RE.match(content) is not None:
                process_end = index
                boundary_start = index
                break
    # A main heading after the process/建议 boundary would be a second lesson or
    # an unrecognised tail; do not silently extract only the first part.
    if any(index > process_end for index, _label in main_headings):
        return _TextbookParse(True)
    objectives = _textbook_section(lines, positions["目标"], positions["准备"])
    if inline_target:
        objectives = inline_target + ("\n" + objectives if objectives else "")
    points_index = positions.get("重难点分析")
    preparation_end = (
        points_index if points_index is not None else positions["过程"]
    )
    preparation = _textbook_section(
        lines,
        positions["准备"] - 1 if inferred_prepare else positions["准备"],
        preparation_end,
    )
    points_text = (
        _textbook_section(lines, points_index, positions["过程"])
        if points_index is not None
        else ""
    )
    process_lines = list(lines[positions["过程"] + 1 : process_end])
    while process_lines and not process_lines[0].strip():
        process_lines.pop(0)
    while process_lines and not process_lines[-1].strip():
        process_lines.pop()
    process_raw = "\n".join(line.rstrip() for line in process_lines)
    inline_boundary = _TEXTBOOK_INLINE_BOUNDARY_RE.search(process_raw)
    if inline_boundary is not None:
        process_raw = process_raw[: inline_boundary.start()].rstrip()
    if len(_TEXTBOOK_FUSED_APPENDIX_RE.findall(process_raw)) >= 2:
        return _TextbookParse(True)
    if not objectives or not preparation or not process_raw:
        return _TextbookParse(True)
    points = _textbook_points(points_text)
    if points is None:
        return _TextbookParse(True)
    process = _format_textbook_process(process_raw)
    if not process.strip():
        return _TextbookParse(True)
    fields = {
        "theme": theme,
        "objectives": objectives,
        "preparation": preparation,
        "key_points": points[0],
        "difficult_points": points[1],
        "process": process,
    }
    if newline != "\n":
        fields = {
            key: value.replace("\n", newline) for key, value in fields.items()
        }
    boundary_text = (
        "\n".join(lines[boundary_start:]) if boundary_start is not None else ""
    )
    return _TextbookParse(
        True,
        fields,
        process_text=process_raw,
        boundary_text=boundary_text,
    )


def _word_key_difficult(text: str) -> tuple[str, str] | None:
    """Split a 活动重难点 block; an unlabeled two-line block is key/difficult."""
    key_points: str | None = None
    difficult_points: str | None = None
    unlabeled: list[str] = []
    for line in text.splitlines():
        content = _strip_known_word_bullets(line).strip()
        if not content:
            continue
        key_match = _WORD_KEY_LABEL_RE.match(content)
        if key_match is not None:
            if key_points is not None:
                return None
            key_points = content[key_match.end() :].strip()
            continue
        difficult_match = _WORD_DIFFICULT_LABEL_RE.match(content)
        if difficult_match is not None:
            if difficult_points is not None:
                return None
            difficult_points = content[difficult_match.end() :].strip()
            continue
        unlabeled.append(content)
    if key_points is not None or difficult_points is not None:
        if unlabeled:
            # A second unexplained item could belong to either label.
            return None
        return key_points or "", difficult_points or ""
    if len(unlabeled) == 1:
        return unlabeled[0], ""
    if len(unlabeled) == 2:
        return unlabeled[0], unlabeled[1]
    if not unlabeled:
        return "", ""
    return None


def _word_labels_allowed(text: str, heading: str) -> bool:
    """Keep unknown labeled sections from being folded into a known field."""
    for line in text.splitlines():
        content = _strip_known_word_bullets(line).strip()
        if not content or _NUMBER_RE.match(content) is not None:
            continue
        if _WORD_ROLE_LABEL_RE.match(content) is not None:
            continue
        if _SPLIT_DIALOGUE_LABEL_RE.match(content) is not None:
            continue
        label_match = _WORD_LINE_LABEL_RE.match(content)
        if label_match is None:
            continue
        label = label_match[1].strip()
        if heading in ("活动重难点", "活动重点", "活动难点") and label in (
            "重点",
            "难点",
        ):
            continue
        if heading == "活动准备" and label.endswith(("准备", "教具", "学具")):
            continue
        if (
            heading == "活动准备"
            and label.startswith(("（", "("))
            and label.endswith(("）", ")"))
        ):
            # Bracketed material sub-labels such as （区域活动）/（家园共育）
            # stay inside the preparation value without opening the whole
            # document to unknown headings.
            continue
        if heading == "活动目标" and label.endswith(
            ("目标", "认知", "技能", "情感", "能力")
        ):
            continue
        if heading == "活动过程":
            if _WORD_EXTRA_SECTION_LABEL_RE.match(content) is not None:
                return False
            if label.endswith(
                (
                    "建议",
                    "小结",
                    "总结",
                    "提问",
                    "回答",
                    "回应",
                    "预设",
                    "指导",
                    "提示",
                    "要求",
                    "规则",
                    "玩法",
                    "观察",
                    "操作",
                )
            ):
                continue
        return False
    return True


def _word_split_headings(
    lines: list[str],
) -> tuple[list[tuple[int, str]], int | None] | None:
    """Find the template headings and the first post-process section."""
    headings: list[tuple[int, str]] = []
    seen: set[str] = set()
    extra_index: int | None = None
    allowed = set(_WORD_SPLIT_HEADINGS) | {"活动重点", "活动难点"}
    for index, line in enumerate(lines):
        stripped = _strip_word_section_decorations(line).strip()
        if not stripped:
            continue
        heading = _WORD_HEADING_RE.match(stripped)
        if heading is not None:
            label = heading[1]
            if label not in allowed or label in seen:
                return None
            seen.add(label)
            headings.append((index, label))
            continue
        if _WORD_POST_PROCESS_SECTION_RE.match(stripped) is not None:
            extra_index = index
            break
        if _WORD_HEADING_PREFIX_RE.match(stripped) is not None:
            return None
        without_bullets = _strip_word_section_decorations(line).strip()
        unnumbered = _NUMBER_RE.sub("", without_bullets).strip()
        # A heading hidden after a bullet/number or written as Markdown is not
        # the unambiguous plain Word template this extractor accepts.
        if _WORD_HEADING_RE.match(unnumbered) is not None:
            return None
        if _WORD_HEADING_PREFIX_RE.match(unnumbered) is not None:
            return None
        if _EXTRA_SPLIT_SECTION_RE.match(unnumbered) is not None:
            if "活动过程" in seen and unnumbered.strip() in (
                "小结",
                "总结",
                "活动小结",
            ):
                continue
            return None
        section_title = re.sub(
            r"[【】\[\]*_'\"“”‘’《》（）()]", "", unnumbered
        ).strip()
        if _WORD_HEADING_RE.match(section_title) is not None:
            return None
        if _EXTRA_SPLIT_SECTION_RE.fullmatch(section_title) is not None:
            if "活动过程" in seen and section_title in (
                "小结",
                "总结",
                "活动小结",
            ):
                continue
            return None
        if _WORD_EXTRA_SECTION_LABEL_RE.match(section_title) is not None:
            return None
        if unnumbered.startswith(("#", "```", "**", "__")):
            return None
    if not {"活动目标", "活动准备", "活动过程"} <= seen:
        return None
    if "活动重难点" in seen and ({"活动重点", "活动难点"} & seen):
        return None
    if extra_index is not None:
        # A next lesson after the extra sections would make the boundary
        # ambiguous; do not silently extract only the first copy.
        for line in lines[extra_index + 1 :]:
            content = _strip_known_word_bullets(line).strip()
            if not content:
                continue
            if (
                _WORD_HEADING_RE.match(content) is not None
                or _WORD_HEADING_PREFIX_RE.match(content) is not None
            ):
                return None
    return headings, extra_index


def _extract_word_split_fields(raw_lesson: str) -> dict[str, str] | None:
    """Extract the plain Word lesson template without inventing content.

    The template has the lesson name on the first line, an optional grade/domain
    metadata line, then 活动目标 / optional 活动重难点 (or 活动重点 + 活动难点) /
    活动准备 / 活动过程.  Values keep every line (including suggestions,
    summaries and dialogue); only the known Word bullet decoration is removed.
    Post-process sections such as 温馨提示 / 活动延伸 / 区域活动 / 日常活动 are
    not folded into 活动过程.  A missing key/difficult point is legitimate and
    is returned as an empty string, allowing a grounded model summary.
    """
    text, newline = _normalize_word_newlines(raw_lesson)
    lines = text.splitlines(keepends=True)
    found = _word_split_headings(lines)
    if found is None:
        return None
    headings, extra_index = found
    preamble = [line for line in lines[: headings[0][0]] if line.strip()]
    parsed_preamble = _word_preamble_fields(preamble)
    if parsed_preamble is None:
        return None
    theme, _metadata, _prefix = parsed_preamble
    contents: dict[str, str] = {}
    for position, (index, label) in enumerate(headings):
        end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        if label == "活动过程" and extra_index is not None and extra_index > index:
            end = min(end, extra_index)
        if label == "活动过程":
            contents[label] = _format_word_process(lines[index + 1 : end])
        else:
            contents[label] = _word_section_text(lines[index + 1 : end])
    for label, value in contents.items():
        if not _word_labels_allowed(value, label):
            return None
    key_points = contents.get("活动重点", "")
    difficult_points = contents.get("活动难点", "")
    combined = contents.get("活动重难点")
    if combined is not None:
        parsed = _word_key_difficult(combined)
        if parsed is None:
            return None
        combined_key, combined_difficult = parsed
        key_points = key_points or combined_key
        difficult_points = difficult_points or combined_difficult
    fields = {
        "theme": theme,
        "objectives": contents.get("活动目标", ""),
        "preparation": contents.get("活动准备", ""),
        "key_points": key_points,
        "difficult_points": difficult_points,
        "process": contents.get("活动过程", ""),
    }
    if newline != "\n":
        fields = {
            key: value.replace("\n", newline) for key, value in fields.items()
        }
    return fields


def extract_labeled_split_fields(raw_lesson: str) -> dict[str, str] | None:
    """Extract an unambiguous six-section lesson without rewriting its body.

    Only new split generation uses this; historical candidates and teacher
    edits never pass through it.  The 2026-12-09 numbered textbook form is
    checked first: if it looks like that form but is ambiguous (two lessons,
    missing/repeated sections, an unrecognised tail), the result is None and no
    looser extractor is tried.  Otherwise the colon-labeled legacy form is
    tried first; the plain Word template (with optional 活动重难点 / 活动重点 /
    活动难点) is a narrow second form.
    """
    if not isinstance(raw_lesson, str):
        return None
    textbook = _parse_textbook_lesson(raw_lesson)
    if textbook.looks:
        return textbook.fields
    matches = list(_LABELED_SPLIT_RE.finditer(raw_lesson))
    if len(matches) != 6 or {m[1] for m in matches} != set(_LABELED_SPLIT_FIELDS):
        return _extract_word_split_fields(raw_lesson)
    if raw_lesson[:matches[0].start()].strip() or _EXTRA_SPLIT_SECTION_RE.search(raw_lesson):
        return _extract_word_split_fields(raw_lesson)
    for line in raw_lesson.splitlines():
        if _LABELED_SPLIT_RE.match(line):
            continue
        # A nested lesson heading makes the top-level boundary ambiguous.
        unnumbered = _NUMBER_RE.sub("", line)
        if _LABELED_SPLIT_RE.match(unnumbered):
            return None
        if unnumbered.lstrip().startswith(("#", "```", "**", "__")):
            return None
        section_label = re.match(r"([^:：]+)[:：]", unnumbered.strip())
        section_title = (section_label[1] if section_label else unnumbered).strip().strip("【】[]*_'\"“”‘’《》（）()")
        if _EXTRA_SPLIT_SECTION_RE.fullmatch(section_title):
            return None
        if _NUMBER_RE.match(line):
            continue
        label = re.match(r"^[ \t\u3000]*([^:：\n]{1,24})[:：]", line)
        if label and label[1].strip() not in ("师", "幼", "教师", "幼儿", "师幼"):
            return None
    fields = {
        _LABELED_SPLIT_FIELDS[match[1]]: raw_lesson[
            match.end():matches[index + 1].start() if index + 1 < len(matches) else len(raw_lesson)
        ].strip()
        for index, match in enumerate(matches)
    }
    if len(fields["theme"].encode("utf-8")) > 256:
        return None
    return fields


def _has_duplicate_word_lesson_sets(raw_lesson: str) -> bool:
    """True when the raw clearly contains two complete Word lesson sets.

    The split extractor already refuses this, but the final candidate gate can
    otherwise accept a candidate that covers only the first lesson because all
    its fields are substrings of the combined raw.  Requiring every one of
    objectives/preparation/process to be repeated avoids treating a single
    duplicated heading as a second lesson.
    """
    text = raw_lesson.replace("\r\n", "\n").replace("\r", "\n")
    counts = {"活动目标": 0, "活动准备": 0, "活动过程": 0}
    for line in text.split("\n"):
        content = _strip_word_section_decorations(line).strip()
        for label in counts:
            if re.match(
                rf"^{label}[ \t\u3000]*(?:[:：]|$)", content
            ) is not None:
                counts[label] += 1
                break
    return all(count >= 2 for count in counts.values())


def validate_split_cleanup(
    raw_lesson: str, fields: list[str], *, tolerant: bool = False
) -> None:
    """Field-by-field split extraction check (order-independent).

    Structural numbering at the start of a line may be normalized between
    Chinese and Arabic forms (and between full-width/half-width parentheses) as
    long as the level and order are preserved.  Known formatting-only Word
    bullets are ignored on both sides at line starts.  Body digits, units,
    letters, facts and step order still have to match.

    ``tolerant`` is used only for the 活动过程 field: dialogue labels, line
    reflow and a reasonable preset answer are accepted as long as the source
    coverage and key-fact sequence still match.  Objectives, preparation and
    key/difficult points always use the strict material/unit check.  The
    numbered textbook process is stricter: after formatting-only labels are
    removed, it must equal the 过程 source exactly, so no dialogue, operation or
    suggestion can be added, omitted or reworded.  A Word/colon process also
    rejects a whole unsupported added sentence (12+ unmatched characters) and a
    raw with two complete Word section sets.
    """
    if not isinstance(raw_lesson, str) or not raw_lesson.strip():
        raise DailyProcessContractError("原始教案为空，无法校验拆分清理")
    if _has_duplicate_word_lesson_sets(raw_lesson):
        raise DailyProcessContractError(
            "原始教案包含两套完整 Word 栏目，无法安全判定单篇，请交教师核对"
        )
    textbook = _parse_textbook_lesson(raw_lesson)
    if textbook.looks and textbook.fields is None:
        raise DailyProcessContractError(
            "教材教案包含多篇教案、缺少栏目或结构不明确，无法安全拆分，请交教师核对"
        )
    # Compare the same structural boundary on both sides: “活动目标：1. …”
    # in the source and “1. …” at the start of an extracted field.  This is a
    # comparison view only; neither the teacher's source nor candidate changes.
    stage_bullets = tolerant and _word_process_top_bullets_are_stages(raw_lesson)
    comparison_raw = raw_lesson
    if tolerant:
        process_section = _word_process_section_text(raw_lesson)
        if process_section.strip():
            comparison_raw = process_section
    raw_view = _split_word_bullets_view(
        _SPLIT_HEADING_RE.sub(r"\1\n", comparison_raw),
        tolerant=tolerant,
        stage_bullets=stage_bullets,
    )
    if not tolerant and textbook.looks:
        raw_view = _textbook_bullet_view(raw_view)
    raw_for_runs = _normalize_structural_numbers(
        _normalize_split_dialogue(raw_view)
    )
    raw_norm = _CLEANUP_DROP.sub("", raw_for_runs)
    for value in fields:
        if not isinstance(value, str) or not value.strip():
            continue
        value_view = _split_word_bullets_view(
            value, tolerant=tolerant, stage_bullets=stage_bullets
        )
        if not tolerant and textbook.looks:
            value_view = _textbook_bullet_view(value_view)
        value_for_runs = _normalize_structural_numbers(
            _normalize_split_dialogue(value_view)
        )
        norm = _CLEANUP_DROP.sub("", value_for_runs)
        if not norm:
            continue
        for run in re.findall(r"[A-Za-z0-9]+", value_for_runs):
            if run not in raw_for_runs:
                raise DailyProcessContractError(
                    "拆分结果包含原文没有的字母或数字，交教师核对"
                )
        if tolerant and not textbook.looks:
            # Judge the unsupported addition per candidate line/sentence.  A
            # single OCR typo repeated in many different lines must not sum to
            # a false "new sentence"; a whole appended teacher-action line has
            # a large local addition and is rejected.  The 12-character floor
            # preserves the existing short preset-answer/wording cleanup.
            for line in value.splitlines():
                if not line.strip():
                    continue
                line_view = _split_word_bullets_view(
                    line, tolerant=tolerant, stage_bullets=stage_bullets
                )
                line_norm = _CLEANUP_DROP.sub(
                    "",
                    _normalize_structural_numbers(
                        _normalize_split_dialogue(line_view)
                    ),
                )
                if len(line_norm) < 12:
                    continue
                ratio, window = _best_local_match(line_norm, raw_norm)
                matched = sum(
                    block.size
                    for block in difflib.SequenceMatcher(
                        None, line_norm, window, autojunk=False
                    ).get_matching_blocks()
                )
                if ratio < 0.85 or len(line_norm) - matched >= 12:
                    raise DailyProcessContractError(
                        "拆分过程包含原文没有的完整语句，交教师核对"
                    )
        if tolerant and textbook.looks:
            # The textbook layout has no Word private-use bullets or reflow
            # ambiguity: every stage, operation and 师/幼 utterance is already
            # on its own line.  Exact equality after label/number normalization
            # rejects invented child answers, reworded teacher speech and a
            # swallowed 建议 tail while still accepting the editor's 一、/师：
            # formatting.
            if norm != raw_norm:
                raise DailyProcessContractError(
                    "教材活动过程必须保留原文的环节、操作和师幼发言，不能增删或改写"
                )
            continue
        if norm in raw_norm:
            continue
        if len(norm) <= 32:
            ratio, window = _best_local_match(norm, raw_norm)
            minimum = 0.5 if len(norm) <= 4 else 0.85
            if ratio < minimum:
                raise DailyProcessContractError(
                    "拆分字段缺少原文依据：只允许明显错字、标点和误入字母清理，请交教师核对"
                )
            facts_match = _format_facts(norm) == _format_facts(window)
            if not tolerant:
                facts_match = facts_match and (
                    _fact_marks(norm) == _fact_marks(window)
                )
            if not facts_match:
                raise DailyProcessContractError(
                    "拆分字段的数字、单位或事实与原文不一致，交教师核对"
                )
        else:
            # Fast path for a field that is still an exact source window.
            anchor = min(64, len(norm))
            position = raw_norm.find(norm[:anchor])
            if position >= 0:
                window = raw_norm[position : position + len(norm) + 16]
                prefix = 0
                while (
                    prefix < len(norm)
                    and prefix < len(window)
                    and norm[prefix] == window[prefix]
                ):
                    prefix += 1
                suffix = 0
                while (
                    suffix < len(norm) - prefix
                    and suffix < len(window) - prefix
                    and norm[len(norm) - 1 - suffix]
                    == window[len(window) - 1 - suffix]
                ):
                    suffix += 1
                if prefix + suffix >= len(norm) - 4:
                    if tolerant:
                        if _format_facts(norm) == _format_facts(
                            window[: len(norm)]
                        ):
                            continue
                    elif _sensitive(norm) == _sensitive(window[: len(norm)]):
                        continue
            # The required hierarchy may split the same source speech into
            # several lines, add 师/幼 markers and a short preset answer.  After
            # those formatting labels are removed, most of the field must still
            # be matched in source order, and the source span between the first
            # and last match may not contain a silently omitted step.  This
            # keeps reordering, deletion and a different lesson rejected.
            matcher = difflib.SequenceMatcher(None, norm, raw_norm, autojunk=False)
            blocks = [
                block for block in matcher.get_matching_blocks() if block.size
            ]
            matched = sum(block.size for block in blocks)
            coverage = matched / len(norm) if norm else 0.0
            if blocks:
                first = blocks[0].b
                last = blocks[-1].b + blocks[-1].size
                span = last - first
            else:
                first = last = 0
                span = 0
            raw_coverage = matched / span if span else 0.0
            if coverage < 0.8 or raw_coverage < 0.9:
                raise DailyProcessContractError(
                    "拆分字段缺少原文依据：只允许明显错字、标点和误入字母清理，请交教师核对"
                )
            if _format_facts(norm) != _format_facts(raw_norm[first:last]):
                raise DailyProcessContractError(
                    "拆分字段的数字、单位或事实与原文不一致，交教师核对"
                )
            if not tolerant and _fact_marks(norm) != _fact_marks(
                raw_norm[first:last]
            ):
                raise DailyProcessContractError(
                    "拆分字段的数字、单位或事实与原文不一致，交教师核对"
                )


def _has_chinese_number_text(number: str | None) -> bool:
    return bool(number) and any(
        character in "一二三四五六七八九十百" for character in number
    )


def raw_has_explicit_key_difficult(raw_lesson: str) -> bool:
    """True when the source itself states a key/difficult point.

    A missing 活动重难点 section is normal in the Word template, and an
    unlabeled two-line 重难点 block may be summarised.  Only an explicit
    "重点：/难点：" value or a separate 活动重点/活动难点 heading with content
    makes the fields source-bound.
    """
    if not isinstance(raw_lesson, str) or not raw_lesson.strip():
        return False
    textbook = _parse_textbook_lesson(raw_lesson)
    if textbook.looks:
        if textbook.fields is None:
            # Ambiguous textbook sources are rejected by the split cleanup
            # check; treating the stated points as source-bound is the safe
            # classification if any caller reaches this helper first.
            return True
        return bool(
            textbook.fields.get("key_points")
            or textbook.fields.get("difficult_points")
        )
    if re.search(
        r"^[ \t\u3000]*(?:活动重点|活动难点|重点|难点)[ \t\u3000]*[:：][ \t\u3000]*\S",
        raw_lesson,
        re.MULTILINE,
    ):
        return True
    lines = raw_lesson.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    current: str | None = None
    for line in lines:
        content = _strip_known_word_bullets(line).strip()
        if not content:
            continue
        heading = _WORD_HEADING_RE.match(content)
        if heading is not None:
            current = heading[1]
            continue
        if current in ("活动重点", "活动难点"):
            return True
        if current == "活动重难点":
            key = _WORD_KEY_LABEL_RE.match(content)
            difficult = _WORD_DIFFICULT_LABEL_RE.match(content)
            if (key is not None and content[key.end() :].strip()) or (
                difficult is not None and content[difficult.end() :].strip()
            ):
                return True
    return False


def validate_inferred_points(raw_lesson: str, values: list[str]) -> None:
    """Allow a source-grounded summary when the lesson has no 重点/难点.

    The summary may use new wording, but it cannot introduce a number, unit,
    letter or a run of unrelated lesson material.  Sensitive characters must
    keep their source order and the character-bigram overlap must stay high
    enough to reject a different lesson's key points.
    """
    if not isinstance(raw_lesson, str) or not raw_lesson.strip():
        raise DailyProcessContractError("原始教案为空，无法校验重点难点")
    raw_for_runs = _normalize_split_dialogue(
        _strip_known_word_bullets(raw_lesson)
    )
    raw_content = _content(raw_for_runs)
    raw_sensitive = _sensitive(raw_for_runs)
    raw_bigrams = {
        raw_content[index : index + 2]
        for index in range(max(0, len(raw_content) - 1))
    }
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        value_for_runs = _normalize_split_dialogue(value)
        for run in re.findall(r"[A-Za-z0-9]+", value_for_runs):
            if run not in raw_for_runs:
                raise DailyProcessContractError(
                    "归纳的重点难点包含原文没有的字母或数字，交教师核对"
                )
        if not _is_subsequence(_sensitive(value_for_runs), raw_sensitive):
            raise DailyProcessContractError(
                "归纳的重点难点数字、单位或事实与原文不一致，交教师核对"
            )
        content = _content(value_for_runs)
        if len(content) < 2:
            continue
        if len(content) >= 4:
            bigrams = {
                content[index : index + 2]
                for index in range(len(content) - 1)
            }
            overlap = len(bigrams & raw_bigrams) / len(bigrams)
            if overlap < 0.35:
                raise DailyProcessContractError(
                    "归纳的重点难点缺少原文依据，交教师核对"
                )
        elif any(character not in raw_content for character in content):
            raise DailyProcessContractError(
                "归纳的重点难点缺少原文依据，交教师核对"
            )


def _word_role_count(text: str, role: str) -> int:
    if role == "幼":
        pattern = r"^[ \t\u3000]*(?:幼|幼儿)[ \t\u3000]*[:：]"
    else:
        pattern = r"^[ \t\u3000]*(?:师|教师)[ \t\u3000]*[:：]"
    return len(re.findall(pattern, text, re.MULTILINE))


def _has_required_process_hierarchy(text: str) -> bool:
    stages = process_stages(text)
    if not stages or stages[0].mode != "cn":
        return False
    if re.search(
        r"^[ \t\u3000]*(?:师|教师|幼|幼儿)[ \t\u3000]*[:：]",
        text,
        re.MULTILINE,
    ) is None:
        return False
    return (
        re.search(
            r"^[ \t\u3000]*(?:\d{1,3}[.．](?!\d)|[（(]\d{1,3}[)）])",
            text,
            re.MULTILINE,
        )
        is not None
    )


def _has_required_textbook_hierarchy(text: str) -> bool:
    """Top-level stages (Chinese or Arabic) plus real 师/幼 speech lines.

    The textbook process marks its child level with ● operations rather than
    Word nested numbers, so the nested-number requirement of the Word helper
    does not apply.  The exact process fidelity check later still guards every
    operation and utterance.
    """
    stages = process_stages(text)
    if not stages or stages[0].mode not in ("cn", "ar"):
        return False
    return (
        re.search(
            r"^[ \t\u3000]*(?:师|教师|幼|幼儿)[ \t\u3000]*[:：]",
            text,
            re.MULTILINE,
        )
        is not None
    )


def merge_split_source_fields(
    source_fields: dict[str, str],
    candidate: dict[str, Any],
    raw_lesson: str,
) -> dict[str, Any]:
    """Prefer source-bound fields, but do not let the source erase formatting.

    Theme/objectives/preparation stay exact source excerpts.  A missing
    key/difficult point may be a grounded summary.  The process may keep the
    provider's hierarchy/dialogue formatting when it is source-faithful and
    actually adds the required 师/幼 hierarchy; otherwise the exact source
    process wins.  Other lessons, invented material and reordered steps still
    fail the normal fidelity gate.
    """
    group = candidate.get("group_activity")
    group = group if isinstance(group, dict) else {}
    merged = {key: value for key, value in source_fields.items()}
    textbook = _parse_textbook_lesson(raw_lesson)
    partial_points = False
    if textbook.looks and textbook.fields is not None:
        has_key = bool(str(textbook.fields.get("key_points") or "").strip())
        has_difficult = bool(
            str(textbook.fields.get("difficult_points") or "").strip()
        )
        partial_points = has_key != has_difficult
    for key in ("key_points", "difficult_points"):
        # A textbook that writes only 重点 (or only 难点) keeps the other field
        # empty; the source did not state it, and the final gate treats the
        # stated field strictly.  Do not fill it with a model summary here.
        if partial_points:
            continue
        candidate_value = group.get(key)
        if (
            not str(merged.get(key) or "").strip()
            and isinstance(candidate_value, str)
            and candidate_value.strip()
        ):
            try:
                validate_inferred_points(raw_lesson, [candidate_value])
            except DailyProcessContractError:
                continue
            merged[key] = candidate_value
    source_process = str(merged.get("process") or "")
    candidate_process = group.get("process")
    hierarchy_ok = isinstance(candidate_process, str) and (
        _has_required_process_hierarchy(candidate_process)
        or (
            textbook.looks
            and _has_required_textbook_hierarchy(candidate_process)
        )
    )
    textbook_lines_ok = not textbook.looks or (
        isinstance(candidate_process, str)
        and len(
            [line for line in candidate_process.splitlines() if line.strip()]
        )
        >= len([line for line in source_process.splitlines() if line.strip()])
    )
    if (
        isinstance(candidate_process, str)
        and candidate_process.strip()
        and source_process.strip()
        and hierarchy_ok
        and textbook_lines_ok
        and len(process_stages(source_process)) == len(process_stages(candidate_process))
        and _word_role_count(candidate_process, "师")
        >= _word_role_count(source_process, "师")
        and _word_role_count(candidate_process, "幼")
        >= _word_role_count(source_process, "幼")
    ):
        try:
            validate_split_cleanup(
                raw_lesson, [candidate_process], tolerant=True
            )
            validate_split_process_boundary(raw_lesson, candidate_process)
        except DailyProcessContractError:
            pass
        else:
            merged["process"] = candidate_process
    return {"group_activity": merged}


def validate_split_process_boundary(raw_lesson: str, process: str) -> None:
    """Reject a process field that swallowed post-process sections.

    The raw lesson keeps 温馨提示 / 活动延伸 / 区域活动 / 日常活动 etc., but they
    are not 活动过程.  If the provider process contains a distinctive line from
    after that boundary, the split is not an acceptable process extraction.
    The numbered textbook form uses 建议 (教学变式 / 活动延伸 / 领域渗透) as the
    same boundary.
    """
    if not isinstance(raw_lesson, str) or not isinstance(process, str):
        return
    textbook = _parse_textbook_lesson(raw_lesson)
    if textbook.looks:
        if textbook.fields is None:
            raise DailyProcessContractError(
                "教材教案包含多篇教案、缺少栏目或结构不明确，无法安全拆分，请交教师核对"
            )
        candidate_lines = {
            _strip_word_section_decorations(line).strip()
            for line in process.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if line.strip()
        }
        for line in textbook.boundary_text.split("\n"):
            content = _strip_word_section_decorations(line).strip()
            if len(content) < 4:
                continue
            if content in candidate_lines:
                raise DailyProcessContractError(
                    "活动过程包含原文活动过程之外的栏目内容，交教师核对"
                )
        return
    text, _newline = _normalize_word_newlines(raw_lesson)
    lines = text.split("\n")
    process_heading: int | None = None
    for index, line in enumerate(lines):
        content = _strip_word_section_decorations(line).strip()
        heading = _WORD_HEADING_RE.match(content)
        if heading is not None and heading[1] == "活动过程":
            process_heading = index
            break
    if process_heading is None:
        return
    boundary: int | None = None
    for index in range(process_heading + 1, len(lines)):
        content = _strip_word_section_decorations(lines[index]).strip()
        if not content:
            continue
        if _WORD_POST_PROCESS_SECTION_RE.match(content) is not None:
            boundary = index
            break
    if boundary is None:
        return
    candidate_lines = {
        _strip_word_section_decorations(line).strip()
        for line in process.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    }
    for line in lines[boundary:]:
        content = _strip_word_section_decorations(line).strip()
        if len(content) < 4:
            continue
        if content in candidate_lines:
            raise DailyProcessContractError(
                "活动过程包含原文活动过程之外的栏目内容，交教师核对"
            )


def validate_adapt_change(
    baseline_process: str | None,
    saved_process: str,
    candidate_process: str,
) -> None:
    """Only one saved step may change or one new step may be added."""
    if not isinstance(baseline_process, str) or not baseline_process.strip():
        raise DailyProcessContractError("缺少已保存的拆分基准，无法校验单环节调整")
    saved = split_process_steps(saved_process)
    final = split_process_steps(candidate_process)
    if not saved or not final:
        raise DailyProcessContractError("活动过程结构无法安全识别，请交教师核对")
    if (len(saved) < 2 or len(final) < 2) and not all(
        step.number is not None for step in saved + final
    ):
        raise DailyProcessContractError("活动过程结构无法安全识别，请交教师核对")
    if len(final) < len(saved):
        raise DailyProcessContractError("适龄调整不得删除活动环节")
    if len(final) > len(saved) + 1:
        raise DailyProcessContractError("适龄调整仅可新增一个环节")
    matcher = difflib.SequenceMatcher(
        None,
        [_identity(step) for step in saved],
        [_identity(step) for step in final],
        autojunk=False,
    )
    modified = added = removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            removed += i2 - i1
        elif tag == "insert":
            added += j2 - j1
        else:
            paired = min(i2 - i1, j2 - j1)
            modified += paired
            removed += (i2 - i1) - paired
            added += (j2 - j1) - paired
    if removed:
        raise DailyProcessContractError("适龄调整不得删除或重排活动环节")
    if modified + added > 1:
        raise DailyProcessContractError("适龄调整仅可修改或新增一个环节")
    validate_adapt_dependencies(saved, final)


_ADAPT_NO_CHANGE_META_RE = re.compile(
    r"(?:无需|不需要|不用|不必)(?:再|做|进行)?(?:调整|修改|改动|改变)|"
    r"(?:保持|维持)原样|原样保留|不做(?:任何)?(?:调整|修改|改动)|"
    r"无(?:变化|改动)"
)
_ADAPT_META_FILLER_RE = re.compile(
    r"(?:这个|本次|该|当前|现在|目前)?(?:活动|课|教案|内容|过程|环节|"
    r"班级|本班|幼儿|孩子|所有|全部|现有|已经|已|完全|都|很|适合|合适|"
    r"因此|所以|可以|能够|直接|使用|进行|保持|维持|原样|不用|不需要|"
    r"无需|不必|再|做|调整|修改|改动|改变|的|了|是|也|就|按)"
)
# Only a placeholder title/declaration, not a teaching action.  Teaching
# actions of any length (for example “闻橙皮”) are accepted.
_ADAPT_GENERIC_STAGE_RE = re.compile(
    r"^(?:(?:新|新增|补充|调整|修改|优化|提升)?"
    r"(?:环节|活动|内容|教学|步骤|过程|方案|设计)|"
    r"导入|结束|开始|准备|整理|待定|略|无|同上|未定)$"
)
# Comparison-only: the teacher's stored text is never rewritten.  Known source
# watermarks and decorative symbols must not create a fake adaptation.
_ADAPT_SOURCE_WATERMARK_RE = re.compile(
    r"(?:本教案来自于屈老师教案网|本教案来自屈老师教案网|"
    r"教案来自[:：]?屈;?老师教;?案网[.。]?)"
)
_ADAPT_DECORATION_ONLY_RE = re.compile(r"[◆◇■□●○★☆▲△▶►✓✔•·※]")


def _adapt_stage_text(text: str) -> str:
    """Formatting-insensitive stage content, preserving teaching facts.

    Only structural line numbers, speaker labels, decorative bullets,
    Markdown markers, whitespace and punctuation are removed.  Teaching
    quantities and durations (for example “一片叶子” or “两分钟”) stay in the
    signature, so a real numeric edit is substantive.  No verb lexicon is used.
    """
    if not isinstance(text, str):
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _WORD_BULLET_RE.sub("", normalized)
    normalized = _WORD_SECTION_DECORATION_RE.sub("", normalized)
    normalized = _ADAPT_DECORATION_ONLY_RE.sub("", normalized)
    normalized = _ADAPT_SOURCE_WATERMARK_RE.sub("", normalized)
    normalized = _NUMBER_RE.sub("", normalized)
    normalized = _SPLIT_DIALOGUE_LABEL_RE.sub("", normalized)
    normalized = normalized.replace("*", "").replace("#", "").replace("`", "")
    return _CLEANUP_DROP.sub("", normalized)


def _adapt_stage_teaching_text(body: str) -> str:
    """Stage body without its first non-empty title line."""
    lines = [
        line
        for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if _adapt_stage_text(line)
    ]
    if len(lines) <= 1:
        return ""
    return _adapt_stage_text("\n".join(lines[1:]))


def _adapt_process_signature(process: str) -> tuple[str, ...]:
    return tuple(_adapt_stage_text(stage.body) for stage in process_stages(process))


def _adapt_copy_of_other_stage(body: str, others: list[str]) -> bool:
    full = _adapt_stage_text(body)
    teaching = _adapt_stage_teaching_text(body)
    for other in others:
        if full and full == _adapt_stage_text(other):
            return True
        other_teaching = _adapt_stage_teaching_text(other)
        if teaching and other_teaching and teaching == other_teaching:
            return True
    return False


def _validate_changed_stage(
    body: str,
    others: list[str],
    original_body: str | None = None,
) -> None:
    content = _adapt_stage_text(body)
    if not content:
        raise DailyProcessContractError(
            "适龄调整的新增或替换环节没有实际教学内容，请写出可实施的教学动作"
        )
    if _ADAPT_GENERIC_STAGE_RE.fullmatch(content):
        raise DailyProcessContractError(
            "适龄调整不能只写空泛环节标题或声明，请写出实际教学动作"
        )
    if original_body is not None:
        teaching = _adapt_stage_teaching_text(body)
        original_teaching = _adapt_stage_teaching_text(original_body)
        if (
            teaching
            and original_teaching
            and teaching == original_teaching
        ):
            raise DailyProcessContractError(
                "适龄调整只改了环节标题，教学正文没有实际变化，请重试"
            )
    if _ADAPT_NO_CHANGE_META_RE.search(content):
        remainder = _ADAPT_NO_CHANGE_META_RE.sub("", content)
        remainder = _ADAPT_META_FILLER_RE.sub("", remainder)
        if len(remainder) < 6:
            raise DailyProcessContractError(
                "适龄调整必须给出实际教学改动，不能只写“无需调整”或保持原样"
            )
    if _adapt_copy_of_other_stage(body, others):
        raise DailyProcessContractError(
            "适龄调整不能复制已有环节冒充新增或替换，请写出本班实际调整"
        )


def _changed_stage_pairs(
    saved: list[ProcessStage], final: list[ProcessStage]
) -> list[tuple[ProcessStage, ProcessStage | None]]:
    matcher = difflib.SequenceMatcher(
        None,
        [_adapt_stage_text(stage.body) for stage in saved],
        [_adapt_stage_text(stage.body) for stage in final],
        autojunk=False,
    )
    pairs: list[tuple[ProcessStage, ProcessStage | None]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            raise DailyProcessContractError("适龄调整不得删除活动环节")
        paired = min(i2 - i1, j2 - j1)
        for offset in range(paired):
            pairs.append((final[j1 + offset], saved[i1 + offset]))
        for offset in range(paired, j2 - j1):
            pairs.append((final[j1 + offset], None))
    return pairs


def validate_adapt_patch_result(
    saved_process: str,
    candidate_process: str,
    *,
    baseline_process: str | None = None,
    process_change: dict[str, Any] | None = None,
) -> None:
    """A generated/edited adapt result must change a real stage.

    This is the v3 and adoption gate.  It rejects no_change, copies, title-only
    edits, formatting/numbering/punctuation-only edits, empty stages and meta
    “无需调整” text, while accepting genuine content changes such as changing a
    teaching quantity.  Old revisions only use this at adoption, never to
    rewrite stored content.
    """
    if not isinstance(saved_process, str) or not saved_process.strip():
        raise DailyProcessContractError("教师已保存过程为空，无法验收适龄调整")
    if not isinstance(candidate_process, str) or not candidate_process.strip():
        raise DailyProcessContractError("适龄调整结果为空，请重新调整")
    saved_sig = _adapt_process_signature(saved_process)
    candidate_sig = _adapt_process_signature(candidate_process)
    if candidate_sig == saved_sig:
        raise DailyProcessContractError(
            "适龄调整没有产生实际变化，请重新调整或手工修改"
        )
    if baseline_process and candidate_sig == _adapt_process_signature(
        baseline_process
    ):
        raise DailyProcessContractError(
            "适龄结果退回了拆分基准，必须保留本班的实际调整"
        )
    operation = (
        process_change.get("operation")
        if isinstance(process_change, dict)
        else None
    )
    saved_stages = process_stages(saved_process)
    final_stages = process_stages(candidate_process)
    baseline_stages = (
        process_stages(baseline_process)
        if isinstance(baseline_process, str) and baseline_process.strip()
        else []
    )
    if not saved_stages or not final_stages:
        raise DailyProcessContractError("活动过程结构无法安全识别，请交教师核对")
    if operation == "no_change":
        raise DailyProcessContractError("新适龄任务不能返回 no_change，必须实际调整")
    if operation in ("replace", "insert"):
        index = (
            process_change.get("step_index")
            if operation == "replace"
            else process_change.get("after_step_index")
        )
        if not isinstance(index, int) or isinstance(index, bool):
            raise DailyProcessContractError("适龄结果缺少有效的环节索引")
        validate_explicit_adapt_change(
            saved_process,
            candidate_process,
            ExplicitAdaptInstruction(str(operation), index, ""),
        )
        if operation == "replace":
            changed = final_stages[index - 1]
            original = saved_stages[index - 1]
            others = [
                stage.body
                for position, stage in enumerate(saved_stages)
                if position != index - 1
            ] + [stage.body for stage in baseline_stages]
            _validate_changed_stage(changed.body, others, original.body)
        else:
            changed = final_stages[index]
            _validate_changed_stage(
                changed.body,
                [stage.body for stage in saved_stages]
                + [stage.body for stage in baseline_stages],
            )
        return

    # Historical full-process candidate: keep the old one-step rule when a
    # baseline is available, then the substantive/content checks above.
    if isinstance(baseline_process, str) and baseline_process.strip():
        validate_adapt_change(baseline_process, saved_process, candidate_process)
    pairs = _changed_stage_pairs(saved_stages, final_stages)
    if not pairs:
        raise DailyProcessContractError(
            "适龄调整没有产生实际变化，请重新调整或手工修改"
        )
    for changed, original in pairs:
        others = [
            stage.body
            for stage in saved_stages
            if original is None or stage.index != original.index
        ] + [stage.body for stage in baseline_stages]
        _validate_changed_stage(
            changed.body, others, original.body if original is not None else None
        )


def validate_split_adaptation_result(
    baseline_process: str, candidate_process: str
) -> None:
    """Merged split adoption must keep a real adaptation over its baseline.

    The teacher may edit several stages at adoption; the case only requires at
    least one substantive change.  Reverting the process to the split baseline,
    formatting-only edits, copies and empty/meta stages are refused.
    """
    if not isinstance(baseline_process, str) or not baseline_process.strip():
        raise DailyProcessContractError("缺少拆分基准，无法验收本班调整")
    if not isinstance(candidate_process, str) or not candidate_process.strip():
        raise DailyProcessContractError("活动过程为空，无法验收本班调整")
    baseline_sig = _adapt_process_signature(baseline_process)
    candidate_sig = _adapt_process_signature(candidate_process)
    if candidate_sig == baseline_sig:
        raise DailyProcessContractError(
            "活动过程仍与拆分基准相同，必须新增或实质修改一个教学环节"
        )
    baseline_stages = process_stages(baseline_process)
    candidate_stages = process_stages(candidate_process)
    if not baseline_stages or not candidate_stages:
        raise DailyProcessContractError("活动过程结构无法安全识别，请交教师核对")
    pairs = _changed_stage_pairs(baseline_stages, candidate_stages)
    if not pairs:
        raise DailyProcessContractError(
            "活动过程仍与拆分基准相同，必须新增或实质修改一个教学环节"
        )
    for changed, original in pairs:
        others = [
            stage.body
            for stage in baseline_stages
            if original is None or stage.index != original.index
        ]
        _validate_changed_stage(
            changed.body, others, original.body if original is not None else None
        )
