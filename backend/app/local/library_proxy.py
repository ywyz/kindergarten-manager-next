"""Local relay for the school activity library (园本活动库).

The desktop never talks to the collaboration database.  This module forwards the
five fixed library endpoints through the same authenticated, allowlisted HTTPS
client used by the rest of ``/api/local/collaboration``: the teacher bearer stays
in this process's memory and every response is re-validated against a strict
wire model before the renderer sees it.

The relay deliberately exposes no local-plan join: the desktop's own SQLite
draft, class, term, date, original lesson plan, photos and children data never
travel to the collaboration service, and the server never returns them.
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.local.errors import LocalError

LIBRARY_BASE = "/library/activities"
MAX_LIMIT = 100
MAX_QUERY = 100
MAX_SECTION_TEXT = 20000
MAX_GAME_NAME = 200
MAX_GAMES = 20
MAX_GROUPS = 4
MAX_TOTAL_SECTION_TEXT = 60000

SectionCode = Literal[
    "morning_games",
    "morning_talk",
    "group_activity",
    "post_group_games",
    "afternoon_outdoor",
]
Grade = Literal["small", "middle", "large"]
ARRAY_SECTIONS = frozenset({"morning_games", "post_group_games"})
SECTION_CODES: tuple[str, ...] = (
    "morning_games",
    "morning_talk",
    "group_activity",
    "post_group_games",
    "afternoon_outdoor",
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# -- sanitized wire shapes ---------------------------------------------------

class LibraryGame(_StrictModel):
    name: str = Field(..., min_length=1)


class LibraryMorningGroup(_StrictModel):
    group_kind: Literal["collective", "free_choice"]
    games: list[LibraryGame] = Field(default_factory=list, max_length=MAX_GAMES)
    focus_guidance: str | None = None
    shared_objectives: str | None = None
    guidance_points: str | None = None


class LibraryMorningTalk(_StrictModel):
    topic: str | None = None
    questions: str | None = None


class LibraryGroupActivity(_StrictModel):
    theme: str | None = None
    objectives: str | None = None
    preparation: str | None = None
    key_points: str | None = None
    difficult_points: str | None = None
    process: str | None = None


class LibraryPostGroup(_StrictModel):
    context_kind: Literal["area", "outdoor", "special_room"]
    area: str | None = None
    games: list[LibraryGame] = Field(default_factory=list, max_length=MAX_GAMES)
    focus_guidance: str | None = None
    objectives: str | None = None
    guidance: str | None = None
    support_strategy: str | None = None


class LibraryAfternoonOutdoor(_StrictModel):
    area: str | None = None
    games: list[LibraryGame] = Field(default_factory=list, max_length=MAX_GAMES)
    observation_focus: str | None = None
    objectives: str | None = None
    guidance: str | None = None
    support_strategy: str | None = None


def _section_model(section_code: str):
    return {
        "morning_games": LibraryMorningGroup,
        "post_group_games": LibraryPostGroup,
        "morning_talk": LibraryMorningTalk,
        "group_activity": LibraryGroupActivity,
        "afternoon_outdoor": LibraryAfternoonOutdoor,
    }[section_code]


class LibrarySection(_StrictModel):
    section_code: SectionCode
    section_title: str = Field(..., min_length=1, max_length=40)
    content_schema_version: int = Field(..., ge=1)
    content: Any

    @model_validator(mode="after")
    def _content_matches_code(self) -> "LibrarySection":
        model = _section_model(self.section_code)
        raw = self.content
        try:
            if self.section_code in ARRAY_SECTIONS:
                if not isinstance(raw, list):
                    raise ValueError("section content must be an array")
                content: Any = [
                    model.model_validate(item).model_dump(mode="json")
                    for item in raw
                ]
            else:
                if not isinstance(raw, dict):
                    raise ValueError("section content must be an object")
                content = model.model_validate(raw).model_dump(mode="json")
        except ValidationError:
            raise ValueError("section content does not match its code") from None
        object.__setattr__(self, "content", content)
        return self


class LibraryActivitySummary(_StrictModel):
    id: UUID
    version_no: int = Field(..., ge=1)
    title: str = Field(..., min_length=1)
    age_band: Grade
    summary: str | None = None
    tags: list[str] = Field(default_factory=list)
    author_teacher_id: UUID | None
    author_name: str
    section_codes: list[SectionCode]
    updated_at: str
    snippet: str | None = None


class LibraryActivityList(_StrictModel):
    items: list[LibraryActivitySummary]
    total: int = Field(..., ge=0)


class LibraryActivityDetail(LibraryActivitySummary):
    teaching_tip: str | None = None
    sections: list[LibrarySection]


class LibraryWithdrawOut(_StrictModel):
    id: UUID
    status: Literal["withdrawn"]
    withdrawn_at: str


# -- request bodies ----------------------------------------------------------

class LibraryGameIn(_StrictModel):
    name: str = Field(..., min_length=1, max_length=MAX_GAME_NAME)


class LibraryMorningGroupIn(_StrictModel):
    group_kind: Literal["collective", "free_choice"]
    games: list[LibraryGameIn] = Field(default_factory=list, max_length=MAX_GAMES)
    focus_guidance: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    shared_objectives: str | None = Field(
        default=None, max_length=MAX_SECTION_TEXT
    )
    guidance_points: str | None = Field(
        default=None, max_length=MAX_SECTION_TEXT
    )


class LibraryMorningTalkIn(_StrictModel):
    topic: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    questions: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)


class LibraryGroupActivityIn(_StrictModel):
    theme: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    objectives: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    preparation: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    key_points: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    difficult_points: str | None = Field(
        default=None, max_length=MAX_SECTION_TEXT
    )
    process: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)


class LibraryPostGroupIn(_StrictModel):
    context_kind: Literal["area", "outdoor", "special_room"]
    area: str | None = Field(default=None, max_length=80)
    games: list[LibraryGameIn] = Field(default_factory=list, max_length=MAX_GAMES)
    focus_guidance: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    objectives: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    guidance: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    support_strategy: str | None = Field(
        default=None, max_length=MAX_SECTION_TEXT
    )


class LibraryAfternoonOutdoorIn(_StrictModel):
    area: str | None = Field(default=None, max_length=80)
    games: list[LibraryGameIn] = Field(default_factory=list, max_length=MAX_GAMES)
    observation_focus: str | None = Field(
        default=None, max_length=MAX_SECTION_TEXT
    )
    objectives: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    guidance: str | None = Field(default=None, max_length=MAX_SECTION_TEXT)
    support_strategy: str | None = Field(
        default=None, max_length=MAX_SECTION_TEXT
    )


def _section_input_model(section_code: str):
    return {
        "morning_games": LibraryMorningGroupIn,
        "post_group_games": LibraryPostGroupIn,
        "morning_talk": LibraryMorningTalkIn,
        "group_activity": LibraryGroupActivityIn,
        "afternoon_outdoor": LibraryAfternoonOutdoorIn,
    }[section_code]


class LibrarySectionIn(_StrictModel):
    section_code: SectionCode
    content_schema_version: int | None = Field(default=None, ge=1, le=1)
    content: Any

    @model_validator(mode="after")
    def _content_matches_code(self) -> "LibrarySectionIn":
        model = _section_input_model(self.section_code)
        raw = self.content
        try:
            if self.section_code in ARRAY_SECTIONS:
                if not isinstance(raw, list) or len(raw) > MAX_GROUPS:
                    raise ValueError("section content must be a bounded array")
                content: Any = [
                    model.model_validate(item).model_dump(
                        mode="json", exclude_none=True
                    )
                    for item in raw
                ]
            else:
                if not isinstance(raw, dict):
                    raise ValueError("section content must be an object")
                content = model.model_validate(raw).model_dump(
                    mode="json", exclude_none=True
                )
        except ValidationError:
            raise ValueError("section content does not match its code") from None
        object.__setattr__(self, "content", content)
        return self


class LibraryPublishIn(_StrictModel):
    title: str = Field(..., min_length=1, max_length=120)
    age_band: Grade
    summary: str | None = Field(default=None, max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=12)
    teaching_tip: str | None = Field(default=None, max_length=8000)
    sections: list[LibrarySectionIn] = Field(..., min_length=1, max_length=5)

    @model_validator(mode="after")
    def _bounded_and_unique(self) -> "LibraryPublishIn":
        seen: set[str] = set()
        total = 0
        for section in self.sections:
            if section.section_code in seen:
                raise ValueError("sections must not repeat a section code")
            seen.add(section.section_code)
            total += _json_text(section.content, 0)
        if total > MAX_TOTAL_SECTION_TEXT:
            raise ValueError("shared section text is too large")
        return self


class LibraryAutoShareIn(LibraryPublishIn):
    """Idempotent auto-share body for the teacher's own daily plan.

    Only the share key (``plan_id`` + ``share_rev``) is added to the existing
    publish fields; the server derives the author, school and share identity from
    the authenticated session, so no author/school/id field is accepted here.  The
    same section allowlist and size bounds as a normal publish apply.
    """

    plan_id: str = Field(..., min_length=1, max_length=64)
    share_rev: int = Field(..., ge=1, strict=True)


class LibraryUpdateIn(LibraryPublishIn):
    expected_version_no: int = Field(..., ge=1, strict=True)


def _json_text(value: Any, depth: int) -> int:
    if depth > 8:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(_json_text(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        return sum(_json_text(item, depth + 1) for item in value)
    return 0


class LibraryQueryIn(_StrictModel):
    q: str | None = Field(default=None, max_length=MAX_QUERY)
    age_band: Grade | None = None
    section_code: SectionCode | None = None
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=20, ge=1, le=MAX_LIMIT)


# -- allowlist ---------------------------------------------------------------

def library_endpoint_allowed(method: str, path: str) -> bool:
    """Return True only for the fixed library endpoints.

    The caller passes the path below ``/api/collaboration``; a query string is
    permitted on the collection and detail GETs only and is ignored for the
    route match (``_send`` still forwards it verbatim).
    """
    raw_path, _, query = path.partition("?")
    if query and method != "GET":
        return False
    parts = raw_path.strip("/").split("/")
    if len(parts) < 2 or parts[0] != "library" or parts[1] != "activities":
        return False
    rest = parts[2:]
    if not rest:
        return method in ("GET", "POST")
    # The literal auto-share segment must be matched before the UUID branch,
    # otherwise it falls through to "not an activity id" and the idempotent
    # share is refused (which is what made the client fall back to a duplicate
    # plain publish).
    if rest == ["auto-share"]:
        return method == "POST"
    try:
        UUID(rest[0])
    except (ValueError, TypeError):
        return False
    if len(rest) == 1:
        return method in ("GET", "PUT")
    if len(rest) == 2 and rest[1] == "withdraw":
        return method == "POST"
    return False


# -- relay -------------------------------------------------------------------

def _relay_error(
    status_code: int, code: str, message: str
) -> LocalError:
    error = LocalError(message)
    error.status_code = status_code
    error.code = code
    return error


class LibraryProxyMixin:
    """Library methods for ``CollaborationProxy`` (duck-typed on its internals).

    ``self._require_session``, ``self._send`` and ``self._validate`` are provided
    by the host proxy; this mixin never reads a token or builds a URL itself.
    """

    MAX_LIBRARY_RESPONSE_BYTES = 2_000_000

    def library_query(self, query: LibraryQueryIn) -> LibraryActivityList:
        generation, token = self._require_session()  # type: ignore[attr-defined]
        params = [
            ("q", query.q),
            ("age_band", query.age_band),
            ("section_code", query.section_code),
            ("offset", str(query.offset)),
            ("limit", str(query.limit)),
        ]
        encoded = "&".join(
            f"{name}={quote(str(value), safe='')}"
            for name, value in params
            if value is not None
        )
        path = f"{LIBRARY_BASE}?{encoded}" if encoded else LIBRARY_BASE
        payload = self._send(  # type: ignore[attr-defined]
            generation, token, "GET", path, None
        )
        return self._validate(  # type: ignore[attr-defined]
            generation, LibraryActivityList, payload
        )

    def library_activity(
        self, activity_id: UUID, version_no: int | None = None
    ) -> LibraryActivityDetail:
        generation, token = self._require_session()  # type: ignore[attr-defined]
        path = f"{LIBRARY_BASE}/{activity_id}"
        if version_no is not None:
            path = f"{path}?version_no={version_no}"
        payload = self._send(  # type: ignore[attr-defined]
            generation, token, "GET", path, None
        )
        return self._validate(  # type: ignore[attr-defined]
            generation, LibraryActivityDetail, payload
        )

    def library_publish(self, data: LibraryPublishIn) -> LibraryActivityDetail:
        generation, token = self._require_session()  # type: ignore[attr-defined]
        payload = self._send(  # type: ignore[attr-defined]
            generation,
            token,
            "POST",
            LIBRARY_BASE,
            data.model_dump(mode="json", exclude_none=True),
        )
        return self._validate(  # type: ignore[attr-defined]
            generation, LibraryActivityDetail, payload
        )

    def library_auto_share(
        self, data: LibraryAutoShareIn
    ) -> LibraryActivityDetail:
        """Relay the idempotent auto-share to the authenticated server route.

        The local proxy forwards only the already-validated publish fields plus
        the share key; it never adds an author, school or share id.  The server
        derives those from the teacher session, so the same stable identity is
        used on every retry and after a restart.
        """
        generation, token = self._require_session()  # type: ignore[attr-defined]
        payload = self._send(  # type: ignore[attr-defined]
            generation,
            token,
            "POST",
            f"{LIBRARY_BASE}/auto-share",
            data.model_dump(mode="json", exclude_none=True),
        )
        return self._validate(  # type: ignore[attr-defined]
            generation, LibraryActivityDetail, payload
        )

    def library_update(
        self, activity_id: UUID, data: LibraryUpdateIn
    ) -> LibraryActivityDetail:
        generation, token = self._require_session()  # type: ignore[attr-defined]
        payload = self._send(  # type: ignore[attr-defined]
            generation,
            token,
            "PUT",
            f"{LIBRARY_BASE}/{activity_id}",
            data.model_dump(mode="json", exclude_none=True),
        )
        return self._validate(  # type: ignore[attr-defined]
            generation, LibraryActivityDetail, payload
        )

    def library_withdraw(self, activity_id: UUID) -> LibraryWithdrawOut:
        generation, token = self._require_session()  # type: ignore[attr-defined]
        payload = self._send(  # type: ignore[attr-defined]
            generation,
            token,
            "POST",
            f"{LIBRARY_BASE}/{activity_id}/withdraw",
            None,
        )
        return self._validate(  # type: ignore[attr-defined]
            generation, LibraryWithdrawOut, payload
        )


def _proxy(request: Request) -> Any:
    proxy = getattr(request.app.state, "collaboration_proxy", None)
    if proxy is None:
        raise _relay_error(
            503,
            "COLLABORATION_NOT_CONFIGURED",
            "未配置在线协作服务地址，请联系部署方",
        )
    return proxy


library_router = APIRouter(
    prefix="/api/local/collaboration/library",
    tags=["collaboration-library"],
)


@library_router.get("/activities", response_model=LibraryActivityList)
def local_library_query(
    q: str | None = Query(default=None, max_length=MAX_QUERY),
    age_band: str | None = Query(default=None),
    section_code: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0, le=100000),
    limit: int = Query(default=20, ge=1, le=MAX_LIMIT),
    proxy: Any = Depends(_proxy),
) -> LibraryActivityList:
    try:
        query = LibraryQueryIn(
            q=q,
            age_band=age_band,  # type: ignore[arg-type]
            section_code=section_code,  # type: ignore[arg-type]
            offset=offset,
            limit=limit,
        )
    except ValidationError:
        raise _relay_error(
            422, "LIBRARY_QUERY_INVALID", "园本活动库查询条件不合法"
        ) from None
    return proxy.library_query(query)


@library_router.get(
    "/activities/{activity_id}", response_model=LibraryActivityDetail
)
def local_library_activity(
    activity_id: UUID,
    version_no: int | None = Query(default=None, ge=1),
    proxy: Any = Depends(_proxy),
) -> LibraryActivityDetail:
    return proxy.library_activity(activity_id, version_no)


@library_router.post("/activities", response_model=LibraryActivityDetail)
def local_library_publish(
    data: LibraryPublishIn,
    proxy: Any = Depends(_proxy),
) -> LibraryActivityDetail:
    return proxy.library_publish(data)


# Registered before the dynamic ``/activities/{activity_id}`` routes so the
# literal segment is never captured as an activity id.
@library_router.post(
    "/activities/auto-share", response_model=LibraryActivityDetail
)
def local_library_auto_share(
    data: LibraryAutoShareIn,
    proxy: Any = Depends(_proxy),
) -> LibraryActivityDetail:
    """Idempotent auto-share of the teacher's own daily plan.

    Same teacher + same plan is one stable library activity on the server: a
    repeated revision or identical content adds nothing, an older revision never
    rolls the order back, and a real change appends one version.  The author and
    school come from the authenticated session only.
    """
    return proxy.library_auto_share(data)


@library_router.put(
    "/activities/{activity_id}", response_model=LibraryActivityDetail
)
def local_library_update(
    activity_id: UUID,
    data: LibraryUpdateIn,
    proxy: Any = Depends(_proxy),
) -> LibraryActivityDetail:
    return proxy.library_update(activity_id, data)


@library_router.post(
    "/activities/{activity_id}/withdraw", response_model=LibraryWithdrawOut
)
def local_library_withdraw(
    activity_id: UUID,
    proxy: Any = Depends(_proxy),
) -> LibraryWithdrawOut:
    return proxy.library_withdraw(activity_id)
