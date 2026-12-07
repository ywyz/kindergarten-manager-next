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
_WORD_GRADE_TOKENS = ("托班", "小班", "中班", "大班", "混龄", "学前", "幼小衔接")
_WORD_DOMAIN_TOKENS = ("健康", "语言", "社会", "科学", "艺术")
_WORD_METADATA_SEPARATOR_RE = re.compile(
    r"[ \t\u3000&＆、,，/／+＋（）()]+"
)
_WORD_KEY_LABEL_RE = re.compile(r"^重点[ \t\u3000]*[:：][ \t\u3000]*")
_WORD_DIFFICULT_LABEL_RE = re.compile(r"^难点[ \t\u3000]*[:：][ \t\u3000]*")
_WORD_ROLE_LABEL_RE = re.compile(r"^(?:师|幼|教师|幼儿|师幼)[ \t\u3000]*[:：]")
_WORD_LINE_LABEL_RE = re.compile(r"^([^:：\n]{1,24})[ \t\u3000]*[:：]")
# Numeric/unit/letter characters and private-use symbols are fact-bearing.
# The two known line-start Word bullets are removed before this check; any
# private-use character that survives is body content.  A typo-only cleanup may
# change other characters, but these must stay in the same order and count.
_SENSITIVE_RE = re.compile(
    r"[0-9０-９A-Za-z一二三四五六七八九十百千万两"
    r"厘米毫米分秒时岁个张把块条只片次遍组人\ue000-\uf8ff]"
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
_GENERIC_ACTION_PHRASES = {
    "动作", "活动", "游戏", "练习", "任务", "内容", "步骤", "环节", "过程",
    "材料", "方式", "方法", "规则", "要求", "玩法", "动作要领",
}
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
        if len(content) < 2 or content in _GENERIC_ACTION_PHRASES:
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
    for match in _NEGATED_ACTION_RE.finditer(text):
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
            if phrase not in phrases:
                phrases.append(phrase)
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

_PATCH_KEYS = frozenset({"operation", "step_index", "after_step_index", "text"})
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


def expand_adapt_patch(
    candidate: Any,
    saved_process: str,
    baseline_process: str | None = None,
) -> dict[str, str]:
    """Expand the local one-step adapt patch into the existing ``{process}``.

    A historical/full ``{"process": ...}`` candidate is returned unchanged.  The
    new provider protocol is exactly one of ``replace`` / ``insert`` /
    ``no_change`` with no extra keys; all other source steps are copied from the
    teacher's saved process, then the existing one-step validator is applied.
    """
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
        elif part in _WORD_DOMAIN_TOKENS:
            domains += 1
        else:
            return False
    return grades == 1 or (grades == 0 and domains >= 2)


def _word_key_difficult(text: str) -> tuple[str, str] | None:
    """Split one 活动重难点 block into key/difficult values without labels."""
    key_points: str | None = None
    difficult_points: str | None = None
    for line in text.splitlines():
        content = _strip_known_word_bullets(line).strip()
        if not content:
            continue
        key_match = _WORD_KEY_LABEL_RE.match(content)
        if key_match is not None:
            if key_points is not None:
                return None
            key_points = content[key_match.end():].strip()
            continue
        difficult_match = _WORD_DIFFICULT_LABEL_RE.match(content)
        if difficult_match is not None:
            if difficult_points is not None:
                return None
            difficult_points = content[difficult_match.end():].strip()
            continue
        # An unlabeled item or a second heading makes this block ambiguous.
        return None
    if key_points is None or difficult_points is None:
        return None
    return key_points, difficult_points


def _word_labels_allowed(text: str, heading: str) -> bool:
    """Keep unknown labeled sections from being folded into a known field."""
    for line in text.splitlines():
        content = _strip_known_word_bullets(line).strip()
        if not content or _NUMBER_RE.match(content) is not None:
            continue
        if _WORD_ROLE_LABEL_RE.match(content) is not None:
            continue
        label_match = _WORD_LINE_LABEL_RE.match(content)
        if label_match is None:
            continue
        label = label_match[1].strip()
        if heading == "活动重难点" and label in ("重点", "难点"):
            continue
        if heading == "活动准备" and label.endswith("准备"):
            continue
        if heading == "活动过程" and (
            label.endswith("建议") or label.endswith("小结")
        ):
            continue
        return False
    return True


def _word_split_headings(lines: list[str]) -> list[tuple[int, str]] | None:
    headings: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        heading = _WORD_HEADING_RE.match(stripped)
        if heading is not None:
            if heading[1] not in _WORD_SPLIT_HEADINGS:
                return None
            headings.append((index, heading[1]))
            continue
        if _WORD_HEADING_PREFIX_RE.match(stripped) is not None:
            return None
        without_bullets = _strip_known_word_bullets(line).strip()
        unnumbered = _NUMBER_RE.sub("", without_bullets).strip()
        # A heading hidden after a bullet/number or written as Markdown is not
        # the unambiguous plain Word template this extractor accepts.
        if _WORD_HEADING_RE.match(unnumbered) is not None:
            return None
        if _WORD_HEADING_PREFIX_RE.match(unnumbered) is not None:
            return None
        if _EXTRA_SPLIT_SECTION_RE.match(unnumbered) is not None:
            return None
        section_title = re.sub(
            r"[【】\[\]*_'\"“”‘’《》（）()]", "", unnumbered
        ).strip()
        if _WORD_HEADING_RE.match(section_title) is not None:
            return None
        if _EXTRA_SPLIT_SECTION_RE.fullmatch(section_title) is not None:
            return None
        if _WORD_EXTRA_SECTION_LABEL_RE.match(section_title) is not None:
            return None
        if unnumbered.startswith(("#", "```", "**", "__")):
            return None
    return headings


def _extract_word_split_fields(raw_lesson: str) -> dict[str, str] | None:
    """Extract the plain Word lesson template with four unique headings.

    The template has the lesson name on the first line, an optional grade/domain
    metadata line, then 活动目标 / 活动重难点 / 活动准备 / 活动过程.  Values
    keep every line (including suggestions and summaries); only the known Word
    bullet decoration is removed and 重点/难点 labels are split into fields.
    """
    lines = raw_lesson.splitlines(keepends=True)
    headings = _word_split_headings(lines)
    if headings is None or len(headings) != 4:
        return None
    labels = [label for _index, label in headings]
    if set(labels) != set(_WORD_SPLIT_HEADINGS):
        return None
    preamble = [line.strip() for line in lines[: headings[0][0]] if line.strip()]
    if not preamble or len(preamble) > 2:
        return None
    theme = _strip_known_word_bullets(preamble[0]).lstrip("\ufeff").strip()
    if not theme or len(theme.encode("utf-8")) > 256:
        return None
    if len(preamble) == 2 and not _word_is_metadata(preamble[1]):
        return None
    contents: dict[str, str] = {}
    for position, (index, label) in enumerate(headings):
        end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        contents[label] = _word_section_text(lines[index + 1 : end])
    for label in _WORD_SPLIT_HEADINGS:
        if not _word_labels_allowed(contents[label], label):
            return None
    key_difficult = _word_key_difficult(contents["活动重难点"])
    if key_difficult is None:
        return None
    key_points, difficult_points = key_difficult
    return {
        "theme": theme,
        "objectives": contents["活动目标"],
        "preparation": contents["活动准备"],
        "key_points": key_points,
        "difficult_points": difficult_points,
        "process": contents["活动过程"],
    }


def extract_labeled_split_fields(raw_lesson: str) -> dict[str, str] | None:
    """Extract an unambiguous six-section lesson without rewriting its body.

    Only new split generation uses this; historical candidates and teacher
    edits never pass through it.  The colon-labeled legacy form is tried first;
    the plain Word template with 活动重难点 is a narrow second form.
    Missing/repeated/nested/unknown headings fall back to the existing model
    extraction and fidelity checks.
    """
    if not isinstance(raw_lesson, str):
        return None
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


def validate_split_cleanup(raw_lesson: str, fields: list[str]) -> None:
    """Field-by-field split extraction check (order-independent).

    Structural numbering at the start of a line may be normalized between
    Chinese and Arabic forms (and between full-width/half-width parentheses) as
    long as the level and order are preserved.  Known formatting-only Word
    bullets are ignored on both sides at line starts.  Body digits, units,
    letters, facts and step order still have to match.
    """
    if not isinstance(raw_lesson, str) or not raw_lesson.strip():
        raise DailyProcessContractError("原始教案为空，无法校验拆分清理")
    # Compare the same structural boundary on both sides: “活动目标：1. …”
    # in the source and “1. …” at the start of an extracted field.  This is a
    # comparison view only; neither the teacher's source nor candidate changes.
    raw_for_runs = _normalize_structural_numbers(
        _strip_known_word_bullets(_SPLIT_HEADING_RE.sub(r"\1\n", raw_lesson))
    )
    raw_norm = _CLEANUP_DROP.sub("", raw_for_runs)
    for value in fields:
        if not isinstance(value, str) or not value.strip():
            continue
        value_for_runs = _normalize_structural_numbers(
            _strip_known_word_bullets(value)
        )
        norm = _CLEANUP_DROP.sub("", value_for_runs)
        if not norm:
            continue
        for run in re.findall(r"[A-Za-z0-9]+", value_for_runs):
            if run not in raw_for_runs:
                raise DailyProcessContractError(
                    "拆分结果包含原文没有的字母或数字，交教师核对"
                )
        if norm in raw_norm:
            continue
        if len(norm) <= 32:
            ratio, window = _best_local_match(norm, raw_norm)
            minimum = 0.5 if len(norm) <= 4 else 0.85
            if ratio < minimum:
                raise DailyProcessContractError(
                    "拆分字段缺少原文依据：只允许明显错字、标点和误入字母清理，请交教师核对"
                )
            if _sensitive(norm) != _sensitive(window):
                raise DailyProcessContractError(
                    "拆分字段的数字、单位或事实与原文不一致，交教师核对"
                )
        else:
            anchor = min(64, len(norm))
            position = raw_norm.find(norm[:anchor])
            if position < 0:
                matcher = difflib.SequenceMatcher(None, norm, raw_norm, autojunk=False)
                match = matcher.find_longest_match(0, len(norm), 0, len(raw_norm))
                if match.size < max(8, min(24, len(norm) // 10)):
                    raise DailyProcessContractError(
                        "拆分字段缺少原文依据：只允许明显错字、标点和误入字母清理，请交教师核对"
                    )
                position = max(0, match.b - match.a)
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
                and norm[len(norm) - 1 - suffix] == window[len(window) - 1 - suffix]
            ):
                suffix += 1
            if prefix + suffix < len(norm) - 4:
                raise DailyProcessContractError(
                    "拆分字段缺少原文依据：只允许明显错字、标点和误入字母清理，请交教师核对"
                )
            if _sensitive(norm) != _sensitive(window[: len(norm)]):
                raise DailyProcessContractError(
                    "拆分字段的数字、单位或事实与原文不一致，交教师核对"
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
