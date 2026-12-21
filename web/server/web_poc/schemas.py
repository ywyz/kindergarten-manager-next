from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

WEEK_DAYS = (
    "2026-12-21",
    "2026-12-22",
    "2026-12-23",
    "2026-12-24",
    "2026-12-25",
)
GAME_KEYS = ("collective_1", "collective_2", "free_choice_1", "focus_area")
MAX_DAY_TEXT = 2000
MAX_GAME_NAME = 200


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def canonical_uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("request_id 必须是有效的 UUID") from exc


class SessionIn(StrictModel):
    teacher: Literal["a", "b", "c", "d"]


class DayIn(StrictModel):
    date: str
    morning_talk_topic: str = Field(max_length=MAX_DAY_TEXT)
    group_activity_theme: str = Field(max_length=MAX_DAY_TEXT)


class GameSlotIn(StrictModel):
    name: str = Field(min_length=1, max_length=MAX_GAME_NAME)
    date: str | None

    @field_validator("name")
    @classmethod
    def _name_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("游戏名称不能为空")
        return value

    @field_validator("date")
    @classmethod
    def _date_must_be_in_week(cls, value: str | None) -> str | None:
        if value is not None and value not in WEEK_DAYS:
            raise ValueError("游戏日期必须是本周五日之一或 null")
        return value


class GamesIn(StrictModel):
    collective_1: GameSlotIn | None
    collective_2: GameSlotIn | None
    free_choice_1: GameSlotIn | None
    focus_area: GameSlotIn | None


class ContentIn(StrictModel):
    days: list[DayIn]
    games: GamesIn

    @field_validator("days")
    @classmethod
    def _days_must_match_week_order(cls, value: list[DayIn]) -> list[DayIn]:
        if [day.date for day in value] != list(WEEK_DAYS):
            raise ValueError("days 必须按顺序包含本周周一至周五五个日期")
        return value


class SaveIn(StrictModel):
    request_id: str
    expected_version: int = Field(ge=0)
    content: ContentIn

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        return canonical_uuid(value)


class ConfirmIn(StrictModel):
    request_id: str
    expected_version: int = Field(ge=0)

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        return canonical_uuid(value)
