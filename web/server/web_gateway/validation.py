from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

GAME_KEYS = ("collective_1", "collective_2", "free_choice_1", "focus_area")
DAY_KEYS = {"date", "morning_talk_topic", "group_activity_theme"}
GAME_SLOT_KEYS = {"name", "date"}
MAX_DAY_TEXT = 2000
MAX_GAME_NAME = 200
MAX_CODE_LENGTH = 512
MAX_REDEEM_TOKEN_LENGTH = 4096
GRADES = ("small", "middle", "large")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class DataError(ValueError):
    pass


def _fail() -> None:
    raise DataError()


def _require_dict(value: Any) -> dict[str, Any]:
    if type(value) is not dict:
        _fail()
    return value

def _require_list(value: Any) -> list[Any]:
    if type(value) is not list:
        _fail()
    return value


def _require_exact_keys(obj: dict[str, Any], keys: set[str]) -> None:
    if set(obj) != keys:
        _fail()


def _parse_str(
    value: Any, *, max_length: int | None = None, nonblank: bool = False
) -> str:
    if type(value) is not str:
        _fail()
    if max_length is not None and len(value) > max_length:
        _fail()
    if nonblank and not value.strip():
        _fail()
    return value


def parse_uuid_value(value: Any) -> str:
    if type(value) is not str or not _UUID_RE.fullmatch(value):
        _fail()
    return str(UUID(value))


def parse_iso_date(value: Any) -> date:
    if type(value) is not str or not _DATE_RE.fullmatch(value):
        _fail()
    try:
        return date.fromisoformat(value)
    except ValueError:
        _fail()


def parse_week_start(value: Any) -> tuple[date, str]:
    parsed = parse_iso_date(value)
    if parsed.weekday() != 0:
        _fail()
    return parsed, parsed.isoformat()


def week_dates_for(week_date: date) -> list[str]:
    return [
        (week_date + timedelta(days=offset)).isoformat() for offset in range(5)
    ]


def _parse_int(value: Any, *, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        _fail()
    return value


def _parse_datetime_text(value: Any) -> str:
    if type(value) is not str or value != value.strip():
        _fail()
    if "T" not in value and " " not in value:
        _fail()
    try:
        datetime.fromisoformat(value)
    except ValueError:
        _fail()
    return value

def parse_strict_json_bytes(raw: bytes) -> Any:
    if not raw:
        raise DataError()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DataError() from exc

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise DataError()
            result[key] = value
        return result

    def reject_constant(value: str) -> Any:
        raise DataError()

    try:
        return json.loads(
            text,
            object_pairs_hook=no_duplicates,
            parse_constant=reject_constant,
        )
    except DataError:
        raise
    except (ValueError, TypeError) as exc:
        raise DataError() from exc

def validate_session_body(raw: Any) -> str:
    obj = _require_dict(raw)
    _require_exact_keys(obj, {"code"})
    return _parse_str(
        obj["code"], max_length=MAX_CODE_LENGTH, nonblank=True
    )


def validate_class_body(raw: Any) -> str:
    obj = _require_dict(raw)
    _require_exact_keys(obj, {"class_id"})
    return parse_uuid_value(obj["class_id"])


def _parse_game_name(value: Any) -> str:
    return _parse_str(
        value, max_length=MAX_GAME_NAME, nonblank=True
    )


def _validate_day_text(value: Any) -> str:
    return _parse_str(value, max_length=MAX_DAY_TEXT)


def validate_content_request(raw: Any, week_dates: list[str]) -> dict[str, Any]:
    obj = _require_dict(raw)
    _require_exact_keys(obj, {"days", "games"})
    raw_days = _require_list(obj["days"])
    if len(raw_days) != 5:
        _fail()
    days: list[dict[str, Any]] = []
    for index, raw_day in enumerate(raw_days):
        day = _require_dict(raw_day)
        _require_exact_keys(day, DAY_KEYS)
        day_date = parse_iso_date(day["date"]).isoformat()
        if day_date != week_dates[index]:
            _fail()
        days.append(
            {
                "date": day_date,
                "morning_talk_topic": _validate_day_text(
                    day["morning_talk_topic"]
                ),
                "group_activity_theme": _validate_day_text(
                    day["group_activity_theme"]
                ),
            }
        )
    raw_games = _require_dict(obj["games"])
    _require_exact_keys(raw_games, set(GAME_KEYS))
    games: dict[str, Any] = {}
    for key in GAME_KEYS:
        raw_slot = raw_games[key]
        if raw_slot is None:
            games[key] = None
            continue
        slot = _require_dict(raw_slot)
        _require_exact_keys(slot, GAME_SLOT_KEYS)
        name = _parse_game_name(slot["name"])
        raw_date = slot["date"]
        if raw_date is None:
            game_date = None
        else:
            game_date = parse_iso_date(raw_date).isoformat()
            if game_date not in week_dates:
                _fail()
        games[key] = {"name": name, "date": game_date}
    return {"days": days, "games": games}

def validate_save_body(
    raw: Any, week_dates: list[str]
) -> tuple[str, int, dict[str, Any]]:
    obj = _require_dict(raw)
    _require_exact_keys(obj, {"request_id", "expected_version", "content"})
    return (
        parse_uuid_value(obj["request_id"]),
        _parse_int(obj["expected_version"], minimum=0),
        validate_content_request(obj["content"], week_dates),
    )


def validate_confirm_body(raw: Any) -> tuple[str, int]:
    obj = _require_dict(raw)
    _require_exact_keys(obj, {"request_id", "expected_version"})
    return (
        parse_uuid_value(obj["request_id"]),
        _parse_int(obj["expected_version"], minimum=0),
    )


def validate_me(raw: Any) -> dict[str, Any]:
    obj = _require_dict(raw)
    return {
        "teacher_id": parse_uuid_value(obj.get("teacher_id")),
        "display_name": _parse_str(
            obj.get("display_name"), nonblank=True
        ),
        "school_id": parse_uuid_value(obj.get("school_id")),
        "school_name": _parse_str(
            obj.get("school_name"), nonblank=True
        ),
    }


def validate_classes(raw: Any) -> list[dict[str, Any]]:
    items = _require_list(raw)
    classes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        obj = _require_dict(item)
        class_id = parse_uuid_value(obj.get("class_id"))
        if class_id in seen:
            _fail()
        seen.add(class_id)
        classes.append(
            {
                "class_id": class_id,
                "display_name": _parse_str(
                    obj.get("display_name"), nonblank=True
                ),
            }
        )
    return classes


def validate_membership(
    raw: Any, *, teacher_id: str, school_id: str
) -> dict[str, Any] | None:
    if raw is None:
        return None
    obj = _require_dict(raw)
    member_teacher = parse_uuid_value(obj.get("teacher_id"))
    member_school = parse_uuid_value(obj.get("school_id"))
    if member_teacher != teacher_id or member_school != school_id:
        _fail()
    _parse_datetime_text(obj.get("selected_at"))
    return {
        "teacher_id": member_teacher,
        "school_id": member_school,
        "class_id": parse_uuid_value(obj.get("class_id")),
        "class_name": _parse_str(
            obj.get("class_name"), nonblank=True
        ),
    }

def validate_promotion(raw: Any, *, class_id: str) -> list[dict[str, Any]]:
    obj = _require_dict(raw)
    if parse_uuid_value(obj.get("class_id")) != class_id:
        _fail()
    _parse_str(obj.get("class_name"), nonblank=True)
    if obj.get("grade") not in GRADES:
        _fail()
    _parse_int(obj.get("version"), minimum=0)
    raw_terms = _require_list(obj.get("terms"))
    terms: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_term in raw_terms:
        term = _require_dict(raw_term)
        term_id = parse_uuid_value(term.get("term_id"))
        if term_id in seen:
            _fail()
        seen.add(term_id)
        start_date = parse_iso_date(term.get("start_date"))
        end_date = parse_iso_date(term.get("end_date"))
        if end_date < start_date:
            _fail()
        terms.append(
            {
                "term_id": term_id,
                "name": _parse_str(term.get("name"), nonblank=True),
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
            }
        )
    return terms


def validate_redeem_response(raw: Any) -> str:
    obj = _require_dict(raw)
    token = obj.get("token")
    if (
        type(token) is not str
        or not token
        or len(token) > MAX_REDEEM_TOKEN_LENGTH
        or any(ord(ch) <= 32 or ord(ch) == 127 for ch in token)
    ):
        _fail()
    return token

def validate_week_content(
    raw: Any, week_dates: list[str]
) -> dict[str, Any]:
    obj = _require_dict(raw)
    if "days" not in obj or "games" not in obj:
        _fail()
    if set(obj) - {"days", "games"}:
        _fail()
    raw_days = _require_list(obj["days"])
    if len(raw_days) > 5:
        _fail()
    day_map: dict[str, dict[str, str]] = {}
    for raw_day in raw_days:
        day = _require_dict(raw_day)
        if set(day) - DAY_KEYS or "date" not in day:
            _fail()
        day_date = parse_iso_date(day["date"]).isoformat()
        if day_date not in week_dates or day_date in day_map:
            _fail()
        topic = day.get("morning_talk_topic")
        theme = day.get("group_activity_theme")
        if topic is not None:
            _validate_day_text(topic)
        if theme is not None:
            _validate_day_text(theme)
        day_map[day_date] = {
            "date": day_date,
            "morning_talk_topic": "" if topic is None else topic,
            "group_activity_theme": "" if theme is None else theme,
        }
    days = [
        day_map.get(
            day,
            {
                "date": day,
                "morning_talk_topic": "",
                "group_activity_theme": "",
            },
        )
        for day in week_dates
    ]
    raw_games = _require_dict(obj["games"])
    if set(raw_games) - set(GAME_KEYS):
        _fail()
    games: dict[str, Any] = {}
    for key in GAME_KEYS:
        raw_slot = raw_games.get(key)
        if raw_slot is None:
            games[key] = None
            continue
        slot = _require_dict(raw_slot)
        if set(slot) - GAME_SLOT_KEYS or "name" not in slot:
            _fail()
        name = _parse_game_name(slot["name"])
        raw_date = slot.get("date")
        if raw_date is None:
            game_date = None
        else:
            game_date = parse_iso_date(raw_date).isoformat()
            if game_date not in week_dates:
                _fail()
        games[key] = {"name": name, "date": game_date}
    return {"days": days, "games": games}

def validate_confirmation_fields(
    raw: Any, *, class_id: str, term_id: str, week_start: str
) -> dict[str, Any]:
    obj = _require_dict(raw)
    confirmation_id = parse_uuid_value(obj.get("confirmation_id"))
    confirmation_version = _parse_int(
        obj.get("confirmation_version"), minimum=1
    )
    version = _parse_int(obj.get("version"), minimum=0)
    if parse_uuid_value(obj.get("class_id")) != class_id:
        _fail()
    if parse_uuid_value(obj.get("term_id")) != term_id:
        _fail()
    week_date, parsed_week_start = parse_week_start(obj.get("week_start"))
    if parsed_week_start != week_start:
        _fail()
    _parse_str(obj.get("class_name"), nonblank=True)
    if obj.get("grade") not in GRADES:
        _fail()
    _parse_str(obj.get("term_name"), nonblank=True)
    raw_by = obj.get("confirmed_by")
    confirmed_by = (
        None if raw_by is None else parse_uuid_value(raw_by)
    )
    confirmed_at = _parse_datetime_text(obj.get("confirmed_at"))
    content = validate_week_content(
        obj.get("content"), week_dates_for(week_date)
    )
    return {
        "confirmation_id": confirmation_id,
        "confirmation_version": confirmation_version,
        "version": version,
        "confirmed_by": confirmed_by,
        "confirmed_at": confirmed_at,
        "content": content,
    }

def validate_week_response(
    raw: Any,
    *,
    class_id: str,
    term_id: str,
    week_start: str,
    week_dates: list[str],
) -> dict[str, Any]:
    obj = _require_dict(raw)
    if parse_uuid_value(obj.get("class_id")) != class_id:
        _fail()
    if parse_uuid_value(obj.get("term_id")) != term_id:
        _fail()
    week_date, parsed_week_start = parse_week_start(obj.get("week_start"))
    if parsed_week_start != week_start:
        _fail()
    if week_dates_for(week_date) != week_dates:
        _fail()
    class_name = _parse_str(obj.get("class_name"), nonblank=True)
    term_name = _parse_str(obj.get("term_name"), nonblank=True)
    version = _parse_int(obj.get("version"), minimum=0)
    content = validate_week_content(obj.get("content"), week_dates)
    raw_confirmation = obj.get("confirmation")
    confirmation = None
    if raw_confirmation is not None:
        confirmation = validate_confirmation_fields(
            raw_confirmation,
            class_id=class_id,
            term_id=term_id,
            week_start=week_start,
        )
    return {
        "class_id": class_id,
        "term_id": term_id,
        "week_start": week_start,
        "class_name": class_name,
        "term_name": term_name,
        "version": version,
        "content": content,
        "confirmation": confirmation,
    }


def validate_optional_echo(raw: Any, expected_request_id: str) -> None:
    obj = _require_dict(raw)
    if "request_id" in obj:
        if parse_uuid_value(obj["request_id"]) != expected_request_id:
            _fail()
    if "replayed" in obj and type(obj["replayed"]) is not bool:
        _fail()

def validate_operation_response(
    raw: Any,
    *,
    class_id: str,
    term_id: str,
    week_start: str,
    week_dates: list[str],
    request_id: str,
) -> dict[str, Any]:
    obj = _require_dict(raw)
    if parse_uuid_value(obj.get("request_id")) != request_id:
        _fail()
    kind = obj.get("kind")
    if kind not in ("save", "confirm"):
        _fail()
    result_obj = _require_dict(obj.get("result"))
    validate_optional_echo(result_obj, request_id)
    if kind == "save":
        week = validate_week_response(
            result_obj,
            class_id=class_id,
            term_id=term_id,
            week_start=week_start,
            week_dates=week_dates,
        )
        return {
            "kind": "save",
            "week": week,
            "confirmation": week["confirmation"],
        }
    confirmation = validate_confirmation_fields(
        result_obj,
        class_id=class_id,
        term_id=term_id,
        week_start=week_start,
    )
    return {"kind": "confirm", "confirmation": confirmation}
