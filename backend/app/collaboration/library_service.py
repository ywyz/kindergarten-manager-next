"""Business transactions for the school activity library (园本活动库).

Every read and write is scoped by the authenticated teacher's own school; no
request body supplies an actor, school or author.  An activity is visible to
every teacher of the same school while it is published, and its current
version is what the list shows.  Version rows and their section rows are
append-only, so a detail opened with an explicit ``version_no`` never changes
under the reader (the adopting teacher's saved plan keeps its own copy).

Only the five shared sections' public fields are stored.  ``search_text`` is
derived on the server from exactly the text this version published inside
those sections, so a keyword search can match the shared body but nothing that
stayed local.
"""

from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping
from uuid import UUID, uuid4

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from .admin_service import AdminPrincipal
from .errors import CollaborationError
from .library_models import (
    LibraryActivity,
    LibraryActivitySection,
    LibraryActivityVersion,
)
from .library_schemas import (
    ARRAY_SECTIONS,
    MAX_GAME_NAME,
    MAX_GROUPS,
    MAX_GAMES,
    MAX_SECTION_TEXT,
    MAX_TAGS,
    MAX_TAG,
    MAX_TOTAL_SECTION_TEXT,
    SECTION_CODES,
    SECTION_TITLES,
    LibraryActivityDetailOut,
    LibraryActivityListOut,
    LibraryActivitySummaryOut,
    SectionOut,
)
from .models import School, Teacher
from .security import TeacherPrincipal

Principal = TeacherPrincipal | AdminPrincipal

SNIPPET_RADIUS = 40
DEFAULT_LIMIT = 20
MAX_LIMIT = 100


# --------------------------------------------------------------------------
# errors
# --------------------------------------------------------------------------

def invalid_library(message: str) -> CollaborationError:
    return CollaborationError(422, "LIBRARY_ACTIVITY_INVALID", message)


def activity_not_found() -> CollaborationError:
    # Deliberately identical for "no such activity", "another school" and
    # "withdrawn": a foreign or withdrawn activity is not distinguishable from
    # a missing one, so an identifier probe reveals nothing.
    return CollaborationError(
        404, "LIBRARY_ACTIVITY_NOT_FOUND", "没有找到该园本活动"
    )


def version_not_found() -> CollaborationError:
    return CollaborationError(
        404, "LIBRARY_VERSION_NOT_FOUND", "没有找到该活动版本"
    )


def version_conflict(current_version_no: int) -> CollaborationError:
    return CollaborationError(
        409,
        "LIBRARY_VERSION_CONFLICT",
        "该园本活动已有新版本，请刷新后重试",
        details={"current_version_no": int(current_version_no)},
    )


def not_author() -> CollaborationError:
    return CollaborationError(
        403, "LIBRARY_NOT_AUTHOR", "只有作者本人可以发布或修订该活动"
    )


def withdrawn() -> CollaborationError:
    return CollaborationError(
        409, "LIBRARY_ACTIVITY_WITHDRAWN", "该活动已撤回，不能继续修订"
    )


def membership_required() -> CollaborationError:
    return CollaborationError(
        409, "CLASS_NOT_SELECTED", "请先选择当前班级"
    )


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _clean_optional(value: object, field: str, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid_library(f"{field} 必须是字符串或 null")
    if "\x00" in value:
        raise invalid_library(f"{field} 不能包含控制字符")
    text = value.strip()
    if not text:
        return None
    if len(text) > limit:
        raise invalid_library(f"{field} 最多 {limit} 个字符")
    return text


def _clean_text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise invalid_library(f"{field} 必须是字符串")
    if "\x00" in value:
        raise invalid_library(f"{field} 不能包含控制字符")
    text = value.strip()
    if not text:
        raise invalid_library(f"{field} 不能为空")
    if len(text) > limit:
        raise invalid_library(f"{field} 最多 {limit} 个字符")
    return text


def _clean_tags(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise invalid_library("tags 必须是字符串数组")
    if len(value) > MAX_TAGS:
        raise invalid_library(f"tags 最多 {MAX_TAGS} 个")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise invalid_library("tags 必须是字符串数组")
        if "\x00" in item:
            raise invalid_library("tags 不能包含控制字符")
        tag = item.strip()
        if not tag:
            continue
        if len(tag) > MAX_TAG:
            raise invalid_library(f"单个标签最多 {MAX_TAG} 个字符")
        if tag in seen:
            continue
        seen.add(tag)
        cleaned.append(tag)
    return cleaned


def _string_list(value: object, field: str) -> list[str]:
    if not isinstance(value, list):
        raise invalid_library(f"{field} 必须是字符串数组")
    return [item for item in value if isinstance(item, str)]


def _game(value: object) -> dict:
    if not isinstance(value, Mapping):
        raise invalid_library("游戏必须是对象")
    name = value.get("name")
    if not isinstance(name, str):
        raise invalid_library("游戏名称必须是字符串")
    name = name.strip()
    if not name:
        raise invalid_library("游戏名称不能为空")
    if len(name) > MAX_GAME_NAME:
        raise invalid_library(f"游戏名称最多 {MAX_GAME_NAME} 个字符")
    return {"name": name}


def _games(value: object) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise invalid_library("games 必须是列表")
    if len(value) > MAX_GAMES:
        raise invalid_library(f"每栏最多 {MAX_GAMES} 个游戏")
    return [_game(item) for item in value]


def _text_field(source: Mapping[str, Any], key: str, field: str) -> str | None:
    return _clean_optional(source.get(key), field, MAX_SECTION_TEXT)


_SECTION_KEYS: dict[str, frozenset[str]] = {
    "morning_games": frozenset(
        {
            "group_id",
            "group_kind",
            "games",
            "focus_guidance",
            "shared_objectives",
            "guidance_points",
        }
    ),
    "morning_talk": frozenset({"topic", "questions"}),
    "group_activity": frozenset(
        {
            "theme",
            "objectives",
            "preparation",
            "key_points",
            "difficult_points",
            "process",
        }
    ),
    "post_group_games": frozenset(
        {
            "group_id",
            "context_kind",
            "area",
            "games",
            "focus_guidance",
            "objectives",
            "guidance",
            "support_strategy",
        }
    ),
    "afternoon_outdoor": frozenset(
        {
            "group_id",
            "area",
            "games",
            "observation_focus",
            "objectives",
            "guidance",
            "support_strategy",
        }
    ),
}
_GAME_KEYS = frozenset({"game_id", "name"})


def _reject_unknown_keys(
    value: Mapping[str, Any],
    allowed: frozenset[str],
    field: str,
) -> None:
    unknown = set(value) - allowed
    if unknown:
        # Unknown keys are refused rather than silently dropped, so a client
        # cannot believe a local field (reflection, photo, raw plan) travelled.
        raise invalid_library(f"{field} 包含不允许的字段")


def _project_group(
    value: object,
    *,
    section_code: str,
    index: int,
) -> dict:
    """Keep only the public allowlist of one game group.

    Local ``group_id``/``game_id`` identities and any other adopted-content
    field are never copied: the allowlist below is the entire stored shape.
    """
    field = f"{section_code}[{index}]"
    if not isinstance(value, Mapping):
        raise invalid_library(f"{field} 必须是对象")
    _reject_unknown_keys(value, _SECTION_KEYS[section_code], field)
    projected: dict[str, Any] = {}
    if section_code == "post_group_games":
        context_kind = value.get("context_kind")
        if context_kind not in ("area", "outdoor", "special_room"):
            raise invalid_library(
                f"{field}.context_kind 必须是 area、outdoor 或 special_room"
            )
        projected["context_kind"] = context_kind
        projected["area"] = _clean_optional(value.get("area"), f"{field}.area", 80)
        for key in (
            "focus_guidance",
            "objectives",
            "guidance",
            "support_strategy",
        ):
            projected[key] = _text_field(value, key, f"{field}.{key}")
    else:
        group_kind = value.get("group_kind")
        if group_kind not in ("collective", "free_choice"):
            raise invalid_library(
                f"{field}.group_kind 必须是 collective 或 free_choice"
            )
        projected["group_kind"] = group_kind
        for key in ("focus_guidance", "shared_objectives", "guidance_points"):
            projected[key] = _text_field(value, key, f"{field}.{key}")
    projected["games"] = _games(value.get("games"))
    return projected


def _project_section_content(
    section_code: str, content: object
) -> dict | list:
    if section_code in ARRAY_SECTIONS:
        if not isinstance(content, list):
            raise invalid_library(f"{section_code} 的内容必须是数组")
        if len(content) > MAX_GROUPS:
            raise invalid_library(f"{section_code} 最多 {MAX_GROUPS} 组")
        return [
            _project_group(item, section_code=section_code, index=index)
            for index, item in enumerate(content)
        ]
    if not isinstance(content, Mapping):
        raise invalid_library(f"{section_code} 的内容必须是对象")
    _reject_unknown_keys(content, _SECTION_KEYS[section_code], section_code)
    if section_code == "morning_talk":
        return {
            key: _text_field(content, key, f"morning_talk.{key}")
            for key in ("topic", "questions")
        }
    if section_code == "group_activity":
        return {
            key: _text_field(content, key, f"group_activity.{key}")
            for key in (
                "theme",
                "objectives",
                "preparation",
                "key_points",
                "difficult_points",
                "process",
            )
        }
    if section_code == "afternoon_outdoor":
        projected = {
            "area": _clean_optional(
                content.get("area"), "afternoon_outdoor.area", 80
            ),
            "games": _games(content.get("games")),
        }
        for key in (
            "observation_focus",
            "objectives",
            "guidance",
            "support_strategy",
        ):
            projected[key] = _text_field(
                content, key, f"afternoon_outdoor.{key}"
            )
        return projected
    raise invalid_library("未知的栏目代码")


def _section_texts(section_code: str, content: object) -> list[str]:
    """Collect exactly the published text of one section for search_text."""
    texts: list[str] = []

    def add(value: object) -> None:
        if isinstance(value, str) and value.strip():
            texts.append(value.strip())

    if isinstance(content, list):
        for group in content:
            if isinstance(group, Mapping):
                add(group.get("area"))
                add(group.get("focus_guidance"))
                for key in (
                    "shared_objectives",
                    "guidance_points",
                    "objectives",
                    "guidance",
                    "support_strategy",
                ):
                    add(group.get(key))
                for game in group.get("games") or []:
                    if isinstance(game, Mapping):
                        add(game.get("name"))
    elif isinstance(content, Mapping):
        add(content.get("area"))
        for key, value in content.items():
            if key == "games":
                for game in value or []:
                    if isinstance(game, Mapping):
                        add(game.get("name"))
                continue
            add(value)
    return texts


def _has_content(content: object) -> bool:
    """True when a section still carries shareable text or a game name.

    A bare venue/area, group kind or context kind on its own is not content;
    the section is only shared when the teacher actually wrote (or named)
    something in it.
    """
    if isinstance(content, list):
        return any(_has_content(group) for group in content)
    if isinstance(content, Mapping):
        for key, value in content.items():
            if key in ("games", "area"):
                if key == "games" and value:
                    return True
                continue
            if key in ("group_kind", "context_kind"):
                continue
            if isinstance(value, str) and value.strip():
                return True
    return False


def _normalize_sections(
    sections: object,
) -> list[tuple[str, dict | list, int, str]]:
    if not isinstance(sections, list):
        raise invalid_library("sections 必须是列表")
    if not sections:
        raise invalid_library("至少选择一个有内容的栏目")
    if len(sections) > len(SECTION_CODES):
        raise invalid_library("栏目数量超过允许范围")
    normalized: list[tuple[str, dict | list, int, str]] = []
    seen: set[str] = set()
    total_text = 0
    for index, raw in enumerate(sections):
        if not isinstance(raw, Mapping):
            raise invalid_library(f"sections[{index}] 必须是对象")
        if set(raw) - {"section_code", "content", "content_schema_version"}:
            raise invalid_library(
                f"sections[{index}] 只能包含 section_code、content、content_schema_version"
            )
        section_code = raw.get("section_code")
        if section_code not in SECTION_CODES:
            raise invalid_library(f"sections[{index}].section_code 不在允许的栏目中")
        if section_code in seen:
            raise invalid_library("同一栏目只能提交一次")
        seen.add(section_code)
        schema_version = raw.get("content_schema_version")
        if schema_version is None:
            schema_version = 1
        if schema_version != 1:
            raise invalid_library("暂不支持该栏目的内容版本")
        content = _project_section_content(section_code, raw.get("content"))
        if not _has_content(content):
            raise invalid_library(
                f"{SECTION_TITLES[section_code]} 没有可分享的内容"
            )
        texts = _section_texts(section_code, content)
        total_text += sum(len(text) for text in texts)
        if total_text > MAX_TOTAL_SECTION_TEXT:
            raise invalid_library("分享内容总长度超过上限")
        normalized.append(
            (
                section_code,
                content,
                int(schema_version),
                "\n".join(texts),
            )
        )
    normalized.sort(key=lambda item: SECTION_CODES.index(item[0]))
    return normalized


def _canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def section_codes_of(session: Session, activity_id: UUID, version_no: int) -> list[str]:
    codes = session.scalars(
        select(LibraryActivitySection.section_code)
        .where(
            LibraryActivitySection.activity_id == activity_id,
            LibraryActivitySection.version_no == version_no,
        )
        .order_by(LibraryActivitySection.section_code)
    ).all()
    return sorted(codes, key=lambda code: SECTION_CODES.index(code))


def _summary_payload(
    activity: LibraryActivity,
    version: LibraryActivityVersion,
    author_name: str,
    codes: Iterable[str],
    *,
    snippet: str | None = None,
) -> dict:
    return {
        "id": str(activity.id),
        "version_no": version.version_no,
        "title": version.title,
        "age_band": version.age_band,
        "summary": version.summary,
        "tags": _string_list(version.tags_json, "tags"),
        # A detached author (teacher who reset) has no id; the retained label is
        # the only attribution, so a consumer cannot resolve any teacher from it.
        "author_teacher_id": (
            str(activity.author_teacher_id)
            if activity.author_teacher_id is not None
            else None
        ),
        "author_name": author_name,
        "section_codes": list(codes),
        "updated_at": activity.updated_at.isoformat(),
        "snippet": snippet,
    }


def _author_names(session: Session, teacher_ids: Iterable[UUID]) -> dict[UUID, str]:
    ids = [item for item in dict.fromkeys(teacher_ids) if item is not None]
    if not ids:
        return {}
    rows = session.execute(
        select(Teacher.id, Teacher.display_name).where(Teacher.id.in_(ids))
    ).all()
    return {row[0]: row[1] for row in rows}


def _author_label(activity: LibraryActivity, names: Mapping[UUID, str]) -> str:
    """Display name for an activity's author, including a detached author.

    A teacher who reset her data has no author id any more; the retained
    ``author_name_snapshot`` keeps the list/detail readable without pointing at
    any teacher.
    """
    if activity.author_teacher_id is None:
        return activity.author_name_snapshot or "已重置的教师"
    return names.get(activity.author_teacher_id, "已重置的教师")


def _codes_by_version(
    session: Session, keys: Iterable[tuple[UUID, int]]
) -> dict[tuple[UUID, int], list[str]]:
    keys = list(dict.fromkeys(keys))
    if not keys:
        return {}
    activity_ids = {activity_id for activity_id, _ in keys}
    rows = session.execute(
        select(
            LibraryActivitySection.activity_id,
            LibraryActivitySection.version_no,
            LibraryActivitySection.section_code,
        ).where(LibraryActivitySection.activity_id.in_(activity_ids))
    ).all()
    wanted = set(keys)
    grouped: dict[tuple[UUID, int], list[str]] = {}
    for activity_id, version_no, code in rows:
        key = (activity_id, version_no)
        if key not in wanted:
            continue
        grouped.setdefault(key, []).append(code)
    return {
        key: sorted(codes, key=lambda code: SECTION_CODES.index(code))
        for key, codes in grouped.items()
    }


def _snippet(text: str, needle: str) -> str | None:
    if not needle:
        return None
    haystack = text.lower()
    position = haystack.find(needle.lower())
    if position < 0:
        return None
    start = max(0, position - SNIPPET_RADIUS)
    end = min(len(text), position + len(needle) + SNIPPET_RADIUS)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def _like_pattern(needle: str) -> str:
    escaped = (
        needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return f"%{escaped}%"


def _tags_match(session: Session, pattern: str):
    """Portable "one tag contains the needle" predicate for a JSON array.

    MySQL has ``JSON_SEARCH`` over the stored array; SQLite (used by the
    isolated unit suite) uses the bundled ``json_each`` table function.  The
    production path is MySQL, and both are ordinary substring semantics.
    """
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "sqlite":
        tags = func.json_each(
            LibraryActivityVersion.tags_json
        ).table_valued("key", "value")
        return (
            select(tags.c.value)
            .where(
                tags.c.value.is_not(None),
                cast(tags.c.value, String).ilike(pattern, escape="\\"),
            )
            .exists()
        )
    return func.json_search(
        LibraryActivityVersion.tags_json,
        "one",
        pattern,
        "\\",
    ).is_not(None)


# --------------------------------------------------------------------------
# reads
# --------------------------------------------------------------------------

def list_activities(
    session: Session,
    principal: TeacherPrincipal,
    *,
    q: str | None = None,
    age_band: str | None = None,
    section_code: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    if offset < 0:
        raise invalid_library("offset 不得小于 0")
    if not 1 <= limit <= MAX_LIMIT:
        raise invalid_library(f"limit 必须在 1–{MAX_LIMIT} 之间")
    if age_band is not None and age_band not in ("small", "middle", "large"):
        raise invalid_library("age_band 不在允许范围")
    if section_code is not None and section_code not in SECTION_CODES:
        raise invalid_library("section_code 不在允许的栏目中")
    needle = (q or "").strip()
    if len(needle) > 100:
        raise invalid_library("关键词最多 100 个字符")

    base = (
        select(LibraryActivity, LibraryActivityVersion)
        .join(
            LibraryActivityVersion,
            (LibraryActivityVersion.activity_id == LibraryActivity.id)
            & (
                LibraryActivityVersion.version_no
                == LibraryActivity.current_version_no
            ),
        )
        .where(
            LibraryActivity.school_id == principal.school_id,
            LibraryActivity.status == "published",
        )
    )
    if age_band is not None:
        base = base.where(LibraryActivityVersion.age_band == age_band)
    if section_code is not None:
        base = base.where(
            select(LibraryActivitySection.activity_id)
            .where(
                LibraryActivitySection.activity_id == LibraryActivity.id,
                LibraryActivitySection.version_no
                == LibraryActivityVersion.version_no,
                LibraryActivitySection.section_code == section_code,
            )
            .exists()
        )
    if needle:
        pattern = _like_pattern(needle)
        base = base.where(
            or_(
                LibraryActivityVersion.title.ilike(pattern, escape="\\"),
                _tags_match(session, pattern),
                select(LibraryActivitySection.activity_id)
                .where(
                    LibraryActivitySection.activity_id == LibraryActivity.id,
                    LibraryActivitySection.version_no
                    == LibraryActivityVersion.version_no,
                    LibraryActivitySection.search_text.ilike(
                        pattern, escape="\\"
                    ),
                )
                .exists(),
            )
        )

    total = session.scalar(
        select(func.count()).select_from(base.order_by(None).subquery())
    ) or 0

    rows = session.execute(
        base.order_by(
            LibraryActivity.updated_at.desc(), LibraryActivity.id
        )
        .offset(offset)
        .limit(limit)
    ).all()

    names = _author_names(
        session, [activity.author_teacher_id for activity, _ in rows]
    )
    codes = _codes_by_version(
        session, [(activity.id, version.version_no) for activity, version in rows]
    )
    snippets: dict[tuple[UUID, int], str | None] = {}
    if needle and rows:
        activity_ids = [activity.id for activity, _ in rows]
        version_keys = {(a.id, v.version_no) for a, v in rows}
        section_rows = session.execute(
            select(
                LibraryActivitySection.activity_id,
                LibraryActivitySection.version_no,
                LibraryActivitySection.section_code,
                LibraryActivitySection.search_text,
            )
            .where(LibraryActivitySection.activity_id.in_(activity_ids))
            .order_by(
                LibraryActivitySection.activity_id,
                LibraryActivitySection.version_no,
                LibraryActivitySection.section_code,
            )
        ).all()
        for activity_id, version_no, _code, search_text in section_rows:
            key = (activity_id, version_no)
            if key not in version_keys or key in snippets:
                continue
            found = _snippet(search_text or "", needle)
            if found is not None:
                snippets[key] = found
        for activity, version in rows:
            key = (activity.id, version.version_no)
            if key in snippets:
                continue
            for text in (version.title, version.summary):
                found = _snippet(text or "", needle)
                if found is not None:
                    snippets[key] = found
                    break

    items = [
        LibraryActivitySummaryOut.model_validate(
            _summary_payload(
                activity,
                version,
                _author_label(activity, names),
                codes.get((activity.id, version.version_no), []),
                snippet=snippets.get((activity.id, version.version_no)),
            )
        )
        for activity, version in rows
    ]
    return LibraryActivityListOut(items=items, total=int(total)).model_dump(
        mode="json"
    )


def _load_visible(
    session: Session, principal: TeacherPrincipal, activity_id: UUID
) -> tuple[LibraryActivity, LibraryActivityVersion]:
    row = session.execute(
        select(LibraryActivity, LibraryActivityVersion)
        .join(
            LibraryActivityVersion,
            (LibraryActivityVersion.activity_id == LibraryActivity.id)
            & (
                LibraryActivityVersion.version_no
                == LibraryActivity.current_version_no
            ),
        )
        .where(
            LibraryActivity.id == activity_id,
            LibraryActivity.school_id == principal.school_id,
            LibraryActivity.status == "published",
        )
    ).one_or_none()
    if row is None:
        raise activity_not_found()
    return row


def get_activity(
    session: Session,
    principal: TeacherPrincipal,
    activity_id: UUID,
    *,
    version_no: int | None = None,
) -> dict:
    activity, current = _load_visible(session, principal, activity_id)
    if version_no is None:
        version = current
    else:
        if version_no < 1:
            raise version_not_found()
        if version_no > current.version_no:
            raise version_not_found()
        version = session.get(
            LibraryActivityVersion, (activity_id, version_no)
        )
        if version is None:
            raise version_not_found()
    sections = session.scalars(
        select(LibraryActivitySection)
        .where(
            LibraryActivitySection.activity_id == activity_id,
            LibraryActivitySection.version_no == version.version_no,
        )
        .order_by(LibraryActivitySection.section_code)
    ).all()
    names = _author_names(session, [activity.author_teacher_id])
    payload = _summary_payload(
        activity,
        version,
        _author_label(activity, names),
        [section.section_code for section in sections],
    )
    ordered = sorted(
        sections, key=lambda row: SECTION_CODES.index(row.section_code)
    )
    payload["teaching_tip"] = version.teaching_tip
    payload["sections"] = [
        SectionOut(
            section_code=section.section_code,
            section_title=section.section_title,
            content_schema_version=section.content_schema_version,
            content=section.content_json,
        ).model_dump(mode="json")
        for section in ordered
    ]
    return LibraryActivityDetailOut.model_validate(payload).model_dump(
        mode="json"
    )


# --------------------------------------------------------------------------
# writes
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class _NormalizedActivity:
    title: str
    age_band: str
    summary: str | None
    tags: list[str]
    teaching_tip: str | None
    sections: list[tuple[str, dict | list, int, str]]


def _normalize_activity(
    *,
    title: object,
    age_band: object,
    summary: object,
    tags: object,
    teaching_tip: object,
    sections: object,
) -> _NormalizedActivity:
    clean_title = _clean_text(title, "title", 120)
    if age_band not in ("small", "middle", "large"):
        raise invalid_library("适用年级必须是 small、middle 或 large")
    clean_summary = _clean_optional(summary, "summary", 1000)
    clean_tags = _clean_tags(tags)
    clean_tip = _clean_optional(teaching_tip, "teaching_tip", 8000)
    normalized_sections = _normalize_sections(sections)
    return _NormalizedActivity(
        title=clean_title,
        age_band=age_band,
        summary=clean_summary,
        tags=clean_tags,
        teaching_tip=clean_tip,
        sections=normalized_sections,
    )


def _insert_version(
    session: Session,
    activity: LibraryActivity,
    normalized: _NormalizedActivity,
    version_no: int,
    now: datetime,
) -> LibraryActivityVersion:
    version = LibraryActivityVersion(
        activity_id=activity.id,
        version_no=version_no,
        title=normalized.title,
        age_band=normalized.age_band,
        summary=normalized.summary,
        tags_json=normalized.tags,
        teaching_tip=normalized.teaching_tip,
        published_at=now,
    )
    session.add(version)
    # The section rows carry a composite foreign key to this exact version.
    # There is no ORM relationship between the two mappers, so ordering is
    # not inferred from unit-of-work dependencies alone; flushing the parent
    # version first (still inside the caller's transaction) guarantees the
    # referenced row exists before any child INSERT on MySQL.
    session.flush()
    for section_code, content, schema_version, search_text in normalized.sections:
        session.add(
            LibraryActivitySection(
                activity_id=activity.id,
                version_no=version_no,
                section_code=section_code,
                section_title=SECTION_TITLES[section_code],
                content_json=content,
                content_schema_version=schema_version,
                search_text=search_text,
            )
        )
    session.flush()
    return version


def publish_activity(
    session: Session,
    principal: TeacherPrincipal,
    data: Mapping[str, Any],
) -> dict:
    normalized = _normalize_activity(
        title=data.get("title"),
        age_band=data.get("age_band"),
        summary=data.get("summary"),
        tags=data.get("tags"),
        teaching_tip=data.get("teaching_tip"),
        sections=data.get("sections"),
    )
    activity_id = uuid4()
    now = _utcnow()
    with session.begin():
        # The author and school come from the authenticated principal only.
        activity = LibraryActivity(
            id=activity_id,
            school_id=principal.school_id,
            author_teacher_id=principal.teacher_id,
            status="published",
            current_version_no=1,
            created_at=now,
            updated_at=now,
            withdrawn_at=None,
        )
        session.add(activity)
        session.flush()
        _insert_version(session, activity, normalized, 1, now)
        session.flush()
    return get_activity(session, principal, activity_id)


def share_uid_for(school_id: UUID, teacher_id: UUID, plan_id: str) -> str:
    """Stable, server-derived auto-share identity for one teacher's plan.

    The client never supplies this value.  It mixes the authenticated principal's
    school and teacher with the teacher's own local plan id, so two teachers (or
    two plans) can never address the same activity, and a forged or guessed id in
    a request body is impossible: the server recomputes it from the principal and
    the plan id it is given, and looks the row up by that recomputed value.
    """
    material = f"daily-plan-share\x00{school_id}\x00{teacher_id}\x00{plan_id}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def auto_share_daily_plan(
    session: Session,
    principal: TeacherPrincipal,
    plan_id: object,
    share_rev: object,
    data: Mapping[str, Any],
) -> dict:
    """Idempotent auto-share of a teacher's own daily plan.

    Contract for the desktop editor:

    * the identity is ``share_uid_for(school, teacher, plan_id)`` — stable across
      an app restart, a plan switch or a lost response, because it depends only on
      the authenticated teacher and the plan id, never on a per-request token;
    * ``share_rev`` is the share revision.  Re-sending the *same* revision, or a
      newer revision whose shared content is byte-identical, is a no-op that adds
      neither an activity nor a version and returns the existing one;
    * a newer revision with different shared content appends exactly one version
      row and advances the current version;
    * an *older* revision is answered with the retained current state and never
      rolls the version order back (a late/duplicate request cannot regress the
      library);
    * the author and school always come from the authenticated principal, so a
      body cannot claim another author, and only the five shared sections' public
      fields are ever written — local text, reflections, photos and children data
      never cross this boundary.

    The share is compatible with "reset my data": a reset removes the teacher's
    *link* to these rows, but the already-published shared activity keeps its own
    retained author id and a display name captured at publish time, so it stays
    readable to the school after the teacher resets.
    """
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise invalid_library("plan_id 必须是计划标识")
    if isinstance(share_rev, bool) or not isinstance(share_rev, int) or share_rev < 1:
        raise invalid_library("share_rev 必须是正整数")
    normalized = _normalize_activity(
        title=data.get("title"),
        age_band=data.get("age_band"),
        summary=data.get("summary"),
        tags=data.get("tags"),
        teaching_tip=data.get("teaching_tip"),
        sections=data.get("sections"),
    )
    share_uid = share_uid_for(
        principal.school_id, principal.teacher_id, plan_id
    )
    with session.begin():
        activity = session.scalars(
            select(LibraryActivity)
            .where(
                LibraryActivity.share_uid == share_uid,
                LibraryActivity.school_id == principal.school_id,
                LibraryActivity.author_teacher_id == principal.teacher_id,
            )
            .with_for_update()
        ).one_or_none()
        if activity is None:
            now = _utcnow()
            activity = LibraryActivity(
                id=uuid4(),
                school_id=principal.school_id,
                author_teacher_id=principal.teacher_id,
                status="published",
                current_version_no=1,
                created_at=now,
                updated_at=now,
                withdrawn_at=None,
                share_uid=share_uid,
                share_rev=share_rev,
            )
            session.add(activity)
            session.flush()
            _insert_version(session, activity, normalized, 1, now)
            session.flush()
            activity_id = activity.id
        elif activity.status != "published":
            # A withdrawn share is the author's explicit end of that line; an
            # automatic re-share must not silently republish it.  The caller
            # gets the retained state and the teacher decides explicitly.
            activity_id = activity.id
        else:
            current = session.get(
                LibraryActivityVersion, (activity.id, activity.current_version_no)
            )
            if (
                activity.share_rev is not None
                and share_rev < activity.share_rev
            ):
                # A late or duplicate older request never rolls the order back.
                activity_id = activity.id
            elif activity.share_rev is not None and share_rev == activity.share_rev:
                # Same revision: same content is a pure no-op; a genuinely
                # different body for a revision already recorded is refused
                # rather than silently rewritten.
                if current is None or _version_matches(session, current, normalized):
                    activity_id = activity.id
                else:
                    raise version_conflict(activity.current_version_no)
            elif current is not None and _version_matches(session, current, normalized):
                # A newer revision carrying identical shared content adds no
                # version; only the recorded share revision advances.
                activity.share_rev = share_rev
                activity_id = activity.id
            else:
                new_version_no = activity.current_version_no + 1
                now = _utcnow()
                _insert_version(session, activity, normalized, new_version_no, now)
                activity.current_version_no = new_version_no
                activity.updated_at = now
                activity.share_rev = share_rev
                session.flush()
                activity_id = activity.id
    return get_activity(session, principal, activity_id)


def _version_matches(
    session: Session,
    version: LibraryActivityVersion,
    normalized: _NormalizedActivity,
) -> bool:
    """True when a stored version already equals this normalized share.

    Compares the retained scalar fields and the exact set of stored section rows
    (code, projected content, schema version), so re-sending identical shared
    content — under the same or a newer revision — adds nothing.
    """
    if (
        version.title != normalized.title
        or version.age_band != normalized.age_band
        or (version.summary or None) != (normalized.summary or None)
        or (version.teaching_tip or None) != (normalized.teaching_tip or None)
        or list(version.tags_json or []) != list(normalized.tags)
    ):
        return False
    stored = session.scalars(
        select(LibraryActivitySection).where(
            LibraryActivitySection.activity_id == version.activity_id,
            LibraryActivitySection.version_no == version.version_no,
        )
    ).all()
    stored_map = {
        row.section_code: (row.content_json, int(row.content_schema_version))
        for row in stored
    }
    wanted_map = {
        code: (content, int(schema_version))
        for code, content, schema_version, _search in normalized.sections
    }
    return (
        set(stored_map) == set(wanted_map)
        and all(
            _canonical(stored_map[code][0]) == _canonical(wanted_map[code][0])
            and stored_map[code][1] == wanted_map[code][1]
            for code in stored_map
        )
    )



def update_activity(
    session: Session,
    principal: TeacherPrincipal,
    activity_id: UUID,
    data: Mapping[str, Any],
) -> dict:
    expected_version_no = data.get("expected_version_no")
    if not isinstance(expected_version_no, int) or expected_version_no < 1:
        raise invalid_library("expected_version_no 必须是正整数")
    normalized = _normalize_activity(
        title=data.get("title"),
        age_band=data.get("age_band"),
        summary=data.get("summary"),
        tags=data.get("tags"),
        teaching_tip=data.get("teaching_tip"),
        sections=data.get("sections"),
    )
    with session.begin():
        activity = session.scalars(
            select(LibraryActivity)
            .where(LibraryActivity.id == activity_id)
            .with_for_update()
        ).one_or_none()
        if activity is None or activity.school_id != principal.school_id:
            raise activity_not_found()
        if activity.author_teacher_id != principal.teacher_id:
            raise not_author()
        if activity.status != "published":
            raise withdrawn()
        if activity.current_version_no != expected_version_no:
            raise version_conflict(activity.current_version_no)
        new_version_no = activity.current_version_no + 1
        now = _utcnow()
        _insert_version(session, activity, normalized, new_version_no, now)
        activity.current_version_no = new_version_no
        activity.updated_at = now
        session.flush()
    return get_activity(session, principal, activity_id)


def withdraw_activity(
    session: Session,
    principal: Principal,
    activity_id: UUID,
    *,
    school_id: UUID | None = None,
) -> dict:
    """Withdraw one activity.

    The author may always withdraw her own activity.  A platform administrator
    (the existing admin session that already manages every school) must name
    the authorized school in the path; the activity has to belong to exactly
    that school, so a mismatched or unknown pair is reported as not found and
    no state changes.  Withdrawal keeps the author, every version row and the
    audit timestamps, so the immutable history is preserved.
    """
    is_admin = not isinstance(principal, TeacherPrincipal)
    with session.begin():
        if is_admin:
            if school_id is None:
                raise activity_not_found()
            school = session.get(School, school_id)
            if school is None or school.deleted_at is not None:
                raise activity_not_found()
        else:
            if school_id is not None and school_id != principal.school_id:
                raise activity_not_found()
        activity = session.scalars(
            select(LibraryActivity)
            .where(LibraryActivity.id == activity_id)
            .with_for_update()
        ).one_or_none()
        if activity is None:
            raise activity_not_found()
        if is_admin:
            if activity.school_id != school_id:
                raise activity_not_found()
        else:
            if activity.school_id != principal.school_id:
                raise activity_not_found()
            if activity.author_teacher_id != principal.teacher_id:
                raise not_author()
        now = _utcnow()
        if activity.status != "withdrawn":
            activity.status = "withdrawn"
            activity.withdrawn_at = now
            activity.updated_at = now
            session.flush()
        withdrawn_at = activity.withdrawn_at or now
    return {
        "id": str(activity_id),
        "status": "withdrawn",
        "withdrawn_at": withdrawn_at.isoformat(),
    }
