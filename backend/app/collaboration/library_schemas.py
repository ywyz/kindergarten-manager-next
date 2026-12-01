"""Strict wire schemas for the school activity library.

Only the published section projections cross this boundary.  Section content is
validated against the existing daily-plan ``adopted_content`` contract (see
``app.services.daily_plan_content``) and then projected to an explicit allowlist
of public fields: local group/game identities, reflections, the day's activity
status, raw lesson plans, children data and photos never appear.

The two game-group sections are arrays, every other section is an object.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Grade = Literal["small", "middle", "large"]
SectionCode = Literal[
    "morning_games",
    "morning_talk",
    "group_activity",
    "post_group_games",
    "afternoon_outdoor",
]
SECTION_CODES: tuple[str, ...] = (
    "morning_games",
    "morning_talk",
    "group_activity",
    "post_group_games",
    "afternoon_outdoor",
)
SECTION_TITLES: dict[str, str] = {
    "morning_games": "晨间活动",
    "morning_talk": "晨间谈话",
    "group_activity": "集体活动",
    "post_group_games": "活动后游戏",
    "afternoon_outdoor": "下午户外",
}
ARRAY_SECTIONS = frozenset({"morning_games", "post_group_games"})

MAX_TITLE = 120
MAX_SUMMARY = 1000
MAX_TAG = 24
MAX_TAGS = 12
MAX_TEACHING_TIP = 8000
MAX_SECTION_TEXT = 20000
MAX_GAME_NAME = 200
MAX_GAMES = 20
MAX_GROUPS = 4
MAX_TOTAL_SECTION_TEXT = 60000
MAX_QUERY = 100
MAX_LIMIT = 100
DEFAULT_LIMIT = 20


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# -- projected section content (public allowlist only) ----------------------

class LibraryGameOut(_StrictModel):
    name: str = Field(..., max_length=MAX_GAME_NAME)


class MorningGroupOut(_StrictModel):
    group_kind: Literal["collective", "free_choice"]
    games: list[LibraryGameOut] = Field(..., max_length=MAX_GAMES)
    focus_guidance: str | None = None
    shared_objectives: str | None = None
    guidance_points: str | None = None


class MorningTalkOut(_StrictModel):
    topic: str | None = None
    questions: str | None = None


class GroupActivityOut(_StrictModel):
    theme: str | None = None
    objectives: str | None = None
    preparation: str | None = None
    key_points: str | None = None
    difficult_points: str | None = None
    process: str | None = None


class PostGroupOut(_StrictModel):
    context_kind: Literal["area", "outdoor", "special_room"]
    area: str | None = None
    games: list[LibraryGameOut] = Field(..., max_length=MAX_GAMES)
    focus_guidance: str | None = None
    objectives: str | None = None
    guidance: str | None = None
    support_strategy: str | None = None


class AfternoonOutdoorOut(_StrictModel):
    area: str | None = None
    games: list[LibraryGameOut] = Field(..., max_length=MAX_GAMES)
    observation_focus: str | None = None
    objectives: str | None = None
    guidance: str | None = None
    support_strategy: str | None = None


SectionContent = Union[
    list[MorningGroupOut],
    list[PostGroupOut],
    MorningTalkOut,
    GroupActivityOut,
    AfternoonOutdoorOut,
]


class SectionOut(_StrictModel):
    section_code: SectionCode
    section_title: str
    content_schema_version: int = Field(..., ge=1)
    content: SectionContent


# -- request bodies ---------------------------------------------------------

class LibraryActivityIn(_StrictModel):
    title: str = Field(..., min_length=1, max_length=MAX_TITLE)
    age_band: Grade
    summary: str | None = Field(default=None, max_length=MAX_SUMMARY)
    tags: list[str] = Field(default_factory=list, max_length=MAX_TAGS)
    teaching_tip: str | None = Field(
        default=None, max_length=MAX_TEACHING_TIP
    )
    # Each item is {section_code, content, content_schema_version?}.  The
    # content is validated against the existing adopted-content models by the
    # service, which also rejects unknown/local identity fields by projection.
    sections: list[dict] = Field(..., min_length=1, max_length=5)


class LibraryActivityUpdateIn(LibraryActivityIn):
    expected_version_no: int = Field(..., ge=1, strict=True)


class AutoShareIn(_StrictModel):
    """Idempotent auto-share body for one teacher's own daily plan.

    ``plan_id`` is the teacher's local plan id (opaque to the server); the share
    identity is derived server-side from the authenticated principal plus this
    id, so the client never supplies an author, school or share uid.
    ``share_rev`` is the local plan content version; re-sending the same
    revision or identical content adds no activity and no version.
    """

    plan_id: str = Field(..., min_length=1, max_length=64)
    share_rev: int = Field(..., ge=1, strict=True)
    title: str = Field(..., min_length=1, max_length=MAX_TITLE)
    age_band: Grade
    summary: str | None = Field(default=None, max_length=MAX_SUMMARY)
    tags: list[str] = Field(default_factory=list, max_length=MAX_TAGS)
    teaching_tip: str | None = Field(default=None, max_length=MAX_TEACHING_TIP)
    sections: list[dict] = Field(..., min_length=1, max_length=5)


class LibraryQueryIn(_StrictModel):
    q: str | None = Field(default=None, max_length=MAX_QUERY)
    age_band: Grade | None = None
    section_code: SectionCode | None = None
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=20, ge=1, le=100)


# -- responses --------------------------------------------------------------

class LibraryActivitySummaryOut(_StrictModel):
    id: UUID
    version_no: int = Field(..., ge=1)
    title: str
    age_band: Grade
    summary: str | None = None
    tags: list[str] = Field(default_factory=list)
    author_teacher_id: UUID | None = None
    author_name: str
    section_codes: list[SectionCode]
    updated_at: datetime
    snippet: str | None = None


class LibraryActivityListOut(_StrictModel):
    items: list[LibraryActivitySummaryOut]
    total: int = Field(..., ge=0)


class LibraryActivityDetailOut(LibraryActivitySummaryOut):
    teaching_tip: str | None = None
    sections: list[SectionOut]


class WithdrawOut(_StrictModel):
    id: UUID
    status: Literal["withdrawn"]
    withdrawn_at: datetime
