"""Pydantic request/response models for the local API.

Requests reject unknown fields (``extra="forbid"``) so client-supplied
ownership fields (creator/class/term), ``split_baseline`` or any other
forged field are a 422 ``VALIDATION_ERROR``. Responses keep the reviewed
v1 daily-plan shape minus the legacy weekly projection summary.
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)


class LocalResetSelfIn(BaseModel):
    """Explicit "delete my own data and start over" request.

    ``confirm`` must be exactly true: a missing or false value is refused, so a
    stray or replayed request can never wipe a teacher's data by accident.  The
    request id makes the operation safely retryable.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str
    confirm: bool = False


class LocalInitializeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    display_name: str
    class_name: str
    grade: Literal["small", "middle", "large"]
    term_name: str
    start_date: date
    end_date: date
    school_name: str | None = None


class LocalDailyPlanCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_date: date
    raw_lesson_plan: str | None = None
    adopted_content: dict[str, Any] | None = None
    # 2026-11-29 activity library: section-code -> {activity_id, version_no}.
    # Omitted keeps the create contract; a new plan starts with no sources.
    activity_sources: dict[str, dict[str, Any] | None] | None = None
    # D1B §10.1: pages must send the latest read configuration version;
    # omitting keeps the D1A call contract (the server still resolves the
    # current configuration inside the write lock).
    expected_config_version: int | None = Field(default=None, ge=1, strict=True)


class LocalDailyPlanPatchIn(BaseModel):
    """PATCH body: strict integer version, optional fields, no baseline.

    Omitted fields inherit the current version; explicit
    ``raw_lesson_plan=null`` clears it; ``adopted_content`` must be an
    object when provided. ``split_baseline`` never reaches the service.
    """

    model_config = ConfigDict(extra="forbid")

    expected_content_version: int = Field(..., ge=1, strict=True)
    raw_lesson_plan: str | None = None
    adopted_content: dict[str, Any] | None = None
    # Overlay for sections actually brought in from the garden activity
    # library.  Omitting the whole field inherits the current version's
    # sources; a null value removes that section's source.  Sources are never
    # part of adopted_content, Word or AI input.
    activity_sources: dict[str, dict[str, Any] | None] | None = None


class LocalPlanContentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: int
    raw_lesson_plan: str | None
    split_baseline: dict | None
    adopted_content: dict
    editor_id: str
    created_at: datetime


class LocalDailyPlanOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    class_id: str
    term_id: str
    plan_date: date
    week_number: int
    weekday: int
    calendar_revision_id: str
    creator_id: str
    creator_display_name: str | None
    current_content_id: str
    current_content_version: int
    content: LocalPlanContentOut
    school_name: str | None
    class_name: str
    grade: str
    created_at: datetime
    updated_at: datetime


class LocalDailyPlanListItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    plan_date: date
    week_number: int
    weekday: int
    creator_id: str
    creator_display_name: str | None
    current_content_version: int
    created_at: datetime
    updated_at: datetime


class LocalDailyPlanListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LocalDailyPlanListItemOut]
    total: int
    offset: int
    limit: int


class LocalHistoryContentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    raw_lesson_plan: str | None
    split_baseline: dict | None
    adopted_content: dict
    editor_id: str
    created_at: datetime


class LocalHistoryPlanHeaderOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    class_id: str
    term_id: str
    plan_date: date
    week_number: int
    weekday: int
    calendar_revision_id: str
    creator_id: str
    creator_display_name: str | None
    school_name: str | None
    class_name: str
    grade: str
    created_at: datetime
    updated_at: datetime
    current_content_version: int


class LocalDailyPlanHistoryListItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    created_at: datetime
    is_current: bool
    restored_from_version: int | None = None


class LocalDailyPlanHistoryListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LocalDailyPlanHistoryListItemOut]
    current_content_version: int
    next_before_version: int | None = None


class LocalDailyPlanHistoryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: LocalHistoryPlanHeaderOut
    content: LocalHistoryContentOut
    is_current: bool
    restored_from_version: int | None = None


class LocalHistoryRestorePreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_content_version: int = Field(..., ge=1, strict=True)
    expected_content_version: int = Field(..., ge=1, strict=True)


class LocalHistoryRestorePreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_token: str
    expires_at: datetime
    source_version: int
    current_version: int
    before: LocalHistoryContentOut
    after: LocalHistoryContentOut
    warnings: list[str]


class LocalHistoryRestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    preview_token: str
    expected_content_version: int = Field(..., ge=1, strict=True)


class LocalHistoryRestoreOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    plan_id: str
    source_content_version: int
    before_content_version: int
    content_version: int
    content_id: str
    created_at: datetime


class LocalTermDailyPlanListItemOut(LocalDailyPlanListItemOut):
    """Term-scoped list item: stored ownership is always included."""

    class_id: str
    term_id: str


class LocalTermDailyPlanListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LocalTermDailyPlanListItemOut]
    total: int
    offset: int
    limit: int


class LocalProfileOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str


class LocalClassOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    grade: str
    header_teacher_names: list[str] = Field(default_factory=list)
    caregiver_name: str | None = None


class LocalTermOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    start_date: date
    end_date: date


class LocalCalendarRevisionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    revision_no: int
    library_version: str


class LocalTermContextOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    start_date: date
    end_date: date
    current_calendar_revision_id: str


class LocalContextOut(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    status: Literal["uninitialized", "ready"]
    profile: LocalProfileOut | None = None
    school_name: str | None = None
    class_: LocalClassOut | None = Field(default=None, alias="class")
    term: LocalTermOut | None = None
    calendar_revision: LocalCalendarRevisionOut | None = None
    # D1B increments: the global configuration version, the date whose
    # term/revision this payload resolves and the complete term list.
    config_version: int | None = None
    as_of_date: date | None = None
    terms: list[LocalTermContextOut] = Field(default_factory=list)


class LocalCalendarDayOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    term_id: str | None
    week_number: int | None
    weekday: int | None
    effective_state: str
    date_eligible: bool
    reason: str | None
    revision_id: str | None
    existing_plan_id: str | None


class LocalCalendarOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_date: date
    to_date: date
    items: list[LocalCalendarDayOut]


class LocalHealthOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str


# ---------------------------------------------------------------------------
# Configuration maintenance (D1B §10.2)
# ---------------------------------------------------------------------------


class ConfigProfileChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["profile"]
    display_name: str
    # Complete submission: null clears the school name.
    school_name: str | None


class ConfigCurrentClassChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["current_class"]
    name: str
    grade: Literal["small", "middle", "large"]
    # Omitted keeps the stored value; an explicit [] / null clears.  The API
    # passes ``model_dump(exclude_unset=True)`` so omission stays visible.
    header_teacher_names: list[str] | None = None
    caregiver_name: str | None = None


class ConfigTermCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["term_create"]
    name: str
    start_date: date
    end_date: date


class ConfigTermUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["term_update"]
    term_id: str
    name: str
    start_date: date
    end_date: date
    # Omitted preserves the existing client contract and means false.
    update_existing_documents: bool | None = Field(default=None, strict=True)


class ConfigCalendarOverrideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["calendar_override"]
    term_id: str
    date: date
    # null removes the override (reason must then be null).
    state: Literal["teaching", "non_teaching"] | None
    reason: str | None = None


class ConfigGameLocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["area", "special_room", "outdoor"]
    name: str = Field(..., min_length=1, max_length=80)
    guidance: str | None = Field(default=None, max_length=2000)


class ConfigClassGamesChangeIn(BaseModel):
    """Class game configuration change (D2 Q4 / spec §9.1).

    The current class is always server-derived; no ``class_id`` is accepted
    (``extra="forbid"``). Empty text and null both mean "no text".
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["class_games"]
    locations: list[ConfigGameLocationIn] = Field(
        default_factory=list, max_length=90
    )
    game_scope: str | None = Field(default=None, max_length=8000)
    guidance: str | None = Field(default=None, max_length=8000)


ConfigChangeIn = Annotated[
    Union[
        ConfigProfileChangeIn,
        ConfigCurrentClassChangeIn,
        ConfigTermCreateIn,
        ConfigTermUpdateIn,
        ConfigCalendarOverrideIn,
        ConfigClassGamesChangeIn,
    ],
    Field(discriminator="kind"),
]


class LocalConfigPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_config_version: int = Field(..., ge=1, strict=True)
    change: ConfigChangeIn


class LocalConfigApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_config_version: int = Field(..., ge=1, strict=True)
    change: ConfigChangeIn
    preview_token: str


class ConfigCalendarDiffItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    before_state: str
    after_state: str
    before_week: int | None
    after_week: int | None
    override_before: dict | None
    override_after: dict | None


class ConfigAffectedPlanOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    plan_date: date
    term_id: str
    content_version: int
    stored_week_number: int | None
    proposed_week_number: int | None
    creation_eligible_after: bool
    reasons: list[str]


class ConfigAffectedWeeklyPlanOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    week_anchor_date: date
    term_id: str
    week_number_snapshot: int
    term_start_date: date
    term_end_date: date
    current_draft_version: int
    current_confirmed_version: int | None
    header_retained: bool
    creation_context_retained: bool
    creation_eligible_after: bool
    reasons: list[str]


class ConfigImpactOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retained_header_count: int
    affected_plans: list[ConfigAffectedPlanOut]
    weekly_plans: list[ConfigAffectedWeeklyPlanOut] = Field(default_factory=list)
    weekly_retained_header_count: int = 0
    counts: dict[str, Any]


class LocalConfigPreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_config_version: int
    normalized_change: dict[str, Any]
    changed: bool
    preview_token: str
    expires_at: datetime
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    calendar_diff: list[ConfigCalendarDiffItemOut]
    impact: ConfigImpactOut


class LocalConfigApplyOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["applied", "unchanged"]
    request_id: str
    config_version: int
    changed: bool
    affected_plan_ids: list[str]
    calendar_revision_id: str | None
    # Only set by a ``class_games`` change: the new immutable game revision.
    game_revision_id: str | None = None
    replayed: bool | None = None


class LocalClassGamesOut(BaseModel):
    """Read-only current class game configuration (D2 W2 W5 hand-off)."""

    model_config = ConfigDict(extra="forbid")

    class_id: str
    class_name: str
    grade: str
    config_version: int
    game_revision_id: str
    revision_no: int
    # Apply-ready flat change: kind/locations/game_scope/guidance.
    change: dict[str, Any]


class LocalConfigAITaskCreateIn(BaseModel):
    """Start one class-game-config extraction on the formal AI lifecycle."""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(..., min_length=1, max_length=36)
    expected_config_version: int = Field(..., ge=1, strict=True)
    source_text: str = Field(..., min_length=1, max_length=20_000)

    @field_validator("source_text")
    @classmethod
    def _source_text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source_text 不能只包含空白")
        return value


class LocalConfigAITaskOut(BaseModel):
    task_id: str
    source_kind: Literal["class_game_config"]
    status: str
    reason: str | None
    processing_certainty: str | None
    candidate_id: str | None
    allowed_actions: list[str]
    retry_requires_ack: bool
    config_version: int | None
    created_at: str | None
    updated_at: str | None


class LocalConfigAILatestOut(BaseModel):
    task: LocalConfigAITaskOut | None


class LocalConfigAICandidateOut(BaseModel):
    candidate_id: str
    task_id: str
    task_type: Literal["class_game_config_extract"]
    raw_candidate: dict[str, Any]
    source: dict[str, Any]
    created_at: str | None


class LocalAppearanceOut(BaseModel):
    """Appearance preference; version is independent of config_version."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["light", "dark"]
    version: int


class LocalAppearancePatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["light", "dark"]
    expected_version: int = Field(..., ge=1, strict=True)


# ---------------------------------------------------------------------------
# Desktop weekly plans (engineering spec §4)
# ---------------------------------------------------------------------------


def _strict_iso_date(value: object) -> date:
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("必须是规范 ISO 日期")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError("必须是规范 ISO 日期") from None
    if parsed.isoformat() != value:
        raise ValueError("必须是规范 ISO 日期")
    return parsed


class WeeklyCreatePreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term_id: str
    week_anchor_date: date

    _date = field_validator("week_anchor_date", mode="before")(
        lambda value: _strict_iso_date(value)
    )


class WeeklyCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    term_id: str
    week_anchor_date: date
    expected_config_version: int = Field(..., ge=1, strict=True)
    context_token: str

    _date = field_validator("week_anchor_date", mode="before")(
        lambda value: _strict_iso_date(value)
    )


class WeeklyActivityDomainIn(BaseModel):
    """One teaching day whose unlabelled collective-activity title is judged."""

    model_config = ConfigDict(extra="forbid")

    date: str = Field(..., min_length=10, max_length=10)
    request_id: str | None = None


class WeeklySaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_draft_version: int = Field(..., ge=1, strict=True)
    patch: dict[str, Any]


class WeeklyRefreshPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_draft_version: int = Field(..., ge=1, strict=True)


class WeeklyRefreshIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_draft_version: int = Field(..., ge=1, strict=True)
    preview_token: str


class WeeklyConfirmPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_draft_version: int = Field(..., ge=1, strict=True)
    source_confirmation_id: str | None = Field(
        default=None, min_length=1, max_length=32
    )


class WeeklyConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_draft_version: int = Field(..., ge=1, strict=True)
    context_token: str
    ack_missing: StrictBool = False
    ack_stale: StrictBool = False
    note: str | None = None
    source_confirmation_id: str | None = Field(
        default=None, min_length=1, max_length=32
    )


class LocalDailyExportIn(BaseModel):
    """Export request: closed range, ack flag and the exact context echo.

    Ownership fields are never accepted (extra=forbid). ``ack_missing=true``
    without the complete ``expected_context`` is refused by the service.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: date = Field(..., alias="from")
    to: date
    ack_missing: bool = False
    expected_context: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# D2 AI configuration (engineering spec §5)
# ---------------------------------------------------------------------------


class LocalAIConfigOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ai_config_version: int
    protocol_id: str
    base_url: str | None
    model: str | None
    has_secret: bool
    configured: bool
    ready: bool
    reason: str | None = None


class LocalAIConfigPatchIn(BaseModel):
    """PATCH /api/local/ai/config body (spec §5.2).

    ``protocol_id`` is a required fixed literal. ``base_url`` and ``model`` are
    required non-null, non-empty strings (length caps mirror the service
    check). ``secret`` omitted keeps the current credential; an explicit
    ``null`` is rejected (422). ``model_fields_set`` distinguishes omitted from
    ``null`` for the service layer.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_ai_config_version: int = Field(..., ge=0, strict=True)
    protocol_id: Literal["chat_completions_v1"]
    base_url: str = Field(..., min_length=1, max_length=2048)
    model: str = Field(..., min_length=1, max_length=200)
    secret: str | None = None

    @model_validator(mode="after")
    def _reject_null_secret(self) -> "LocalAIConfigPatchIn":
        if "secret" in self.model_fields_set and self.secret is None:
            raise ValueError("secret 不得为 null")
        return self


class LocalAIConfigClearSecretIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_ai_config_version: int = Field(..., ge=0, strict=True)


class LocalAIConfigOperationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    operation_kind: str
    result: dict[str, Any]
    committed_at: str | None = None


# ---------------------------------------------------------------------------
# D2 W2 personal prompts (engineering spec §5.1-§5.3)
# ---------------------------------------------------------------------------


class LocalPromptFieldOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    default_text: str


class LocalPromptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: str
    personal_revision: int
    contract_version: int
    based_default_revision: int
    required_contract_version: int
    latest_default_revision: int
    guidance: dict[str, str]
    fields: list[LocalPromptFieldOut]
    rejected_default_revision: int | None = None
    adaptation_required: bool
    orphaned_guidance: dict[str, str]


class LocalPromptListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LocalPromptOut]


class LocalPromptDefaultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: str
    contract_version: int
    default_revision: int
    guidance: dict[str, str]
    fields: list[LocalPromptFieldOut]
    bundle_hash: str


class LocalPromptGuidancePatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_personal_revision: int = Field(..., ge=1, strict=True)
    contract_version: int = Field(..., ge=1, strict=True)
    guidance: dict[str, str]


class LocalPromptAcceptDefaultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_personal_revision: int = Field(..., ge=1, strict=True)
    target_contract_version: int = Field(..., ge=1, strict=True)
    target_default_revision: int = Field(..., ge=1, strict=True)
    selected_fields: list[str]


class LocalPromptRejectDefaultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_personal_revision: int = Field(..., ge=1, strict=True)
    target_contract_version: int = Field(..., ge=1, strict=True)
    target_default_revision: int = Field(..., ge=1, strict=True)


class LocalPromptAdaptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_personal_revision: int = Field(..., ge=1, strict=True)
    target_contract_version: int = Field(..., ge=1, strict=True)
    target_default_revision: int = Field(..., ge=1, strict=True)
    guidance: dict[str, str]


class LocalPromptPackageTaskOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: str
    contract_version: int
    default_revision: int


class LocalPromptPackageStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    configured: bool
    state: str
    active_source: str
    release_sequence: int | None = None
    published_at: str | None = None
    notes: str | None = None
    last_checked_at: str | None = None
    last_result: str | None = None
    message: str
    allowed_tasks: list[str]
    package_tasks: list[LocalPromptPackageTaskOut]
    pending_sequence: int | None = None
    client_version: str
    prompt_sync_error: str | None = None


# ---------------------------------------------------------------------------
# D2 W3 AI tasks (engineering spec §5.1-§5.2)
# ---------------------------------------------------------------------------

AI_TASK_TYPES = (
    "daily_lesson_split",
    "daily_process_adapt",
    "daily_other_activities",
    "daily_reflection_generate",
)


class LocalAITaskCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    task_type: Literal[
        "daily_lesson_split",
        "daily_process_adapt",
        "daily_other_activities",
        "daily_reflection_generate",
    ]
    expected_content_version: int = Field(..., ge=1, strict=True)
    target_grade: Literal["small", "middle", "large"]
    # #20: adapt regeneration binds the original candidate and an optional
    # teacher instruction; both are immutable task inputs.
    base_candidate_id: str | None = Field(default=None, min_length=1, max_length=64)
    revision_instruction: str | None = Field(default=None, max_length=500)
    # #27: teacher-provided implementation material is the only evidence the
    # model may use for what actually happened in class.
    implementation_materials: str | None = Field(default=None, max_length=5000)
    # 2026-11-17 feedback: one selected other-activity section, and an
    # unsaved split candidate as the direct source of a pre-adoption adapt.
    target_section: Literal[
        "morning_games",
        "morning_talk",
        "post_group_games",
        "afternoon_outdoor",
    ] | None = None
    source_candidate_id: str | None = Field(
        default=None, min_length=1, max_length=64
    )

    @field_validator(
        "base_candidate_id",
        "revision_instruction",
        "implementation_materials",
        "source_candidate_id",
    )
    @classmethod
    def _strip_optional_adapt_fields(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None


class LocalAITaskActionIn(BaseModel):
    """cancel / resume payload: the current execution reference."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_execution_id: str | None = None


class LocalAITaskRetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_execution_id: str
    ack_duplicate_cost: bool = False


class LocalAITaskExecutionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    generation: int
    ai_config_version: int
    personal_revision: int
    contract_version: int
    default_revision: int
    attempt_no: int | None = None


class LocalAITaskOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    plan_id: str
    task_type: str
    status: str
    reason: str | None = None
    processing_certainty: str
    user_stop_requested: bool
    created_at: str | None = None
    updated_at: str | None = None
    input_summary: dict[str, Any]
    execution: LocalAITaskExecutionOut | None = None
    candidate_id: str | None = None
    allowed_actions: list[str]
    retry_requires_ack: bool


class LocalAITaskListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LocalAITaskOut]
    next_cursor: str | None = None


class LocalAIProgressOut(BaseModel):
    """Read-only streaming progress for one current execution (display only)."""

    model_config = ConfigDict(extra="forbid")

    available: bool
    task_id: str
    execution_id: str | None = None
    attempt_id: str | None = None
    attempt_no: int | None = None
    seq: int = 0
    phase: str = "unavailable"
    elapsed_ms: int = 0
    last_data_age_ms: int | None = None
    reasoning: str = ""
    content_chars: int = 0
    truncated: bool = False


# ---------------------------------------------------------------------------
# D2 W4 candidates and adoption (engineering spec §5.1-§5.3)
# ---------------------------------------------------------------------------


class LocalAICandidateListItemOut(BaseModel):
    """Candidate summary: never carries the candidate body or source text."""

    model_config = ConfigDict(extra="forbid")

    id: str
    plan_id: str
    task_id: str
    execution_id: str
    task_type: str
    contract_version: int
    schema_version: int
    adoption_state: Literal["eligible", "source_changed", "contract_obsolete"]
    available_targets: list[str]
    latest_content_version: int
    created_at: str | None = None


class LocalAICandidateListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LocalAICandidateListItemOut]
    next_cursor: str | None = None


class LocalAICandidateSourceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_version: int | None = None
    target_grade: str | None = None
    dependency_hash: str | None = None
    # The business dependencies actually sent for this candidate.
    dependencies: dict[str, Any]
    # Detail-only: the minimal real source this candidate depends on.
    source_excerpt: dict[str, Any]


class LocalAICandidateOut(LocalAICandidateListItemOut):
    model_config = ConfigDict(extra="forbid")

    raw_candidate: dict[str, Any]
    source: LocalAICandidateSourceOut


class LocalAIAdoptionPreviewIn(BaseModel):
    """Preview body: strict candidate edit plus the selected targets.

    Unknown fields (``group_id``/``game_id``/``split_baseline``/reflection or
    any other) are rejected at the candidate schema layer, never silently
    dropped.
    """

    model_config = ConfigDict(extra="forbid")

    expected_content_version: int = Field(..., ge=1, strict=True)
    selected_targets: list[str]
    edited_candidate: dict[str, Any]
    # Split+adapt merged adoption only.  A normal split draft omits it and
    # keeps the historical preview/adoption behavior.
    source_adapt_candidate_id: str | None = Field(default=None, max_length=64)


class LocalAIAdoptionPreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_token: str
    expires_at: datetime
    content_version: int
    candidate_id: str
    selected_targets: list[str]
    before: dict[str, Any]
    after: dict[str, Any]
    warnings: list[str]


class LocalAIAdoptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_content_version: int = Field(..., ge=1, strict=True)
    preview_token: str


class LocalAIAdoptionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changed: bool
    plan_id: str
    content_id: str
    content_version: int
    candidate_id: str
    selected_targets: list[str]
    request_id: str


# ---------------------------------------------------------------------------
# D4 E09/E10: game observation pages (product C1-C33, Contract §2-§6)
# ---------------------------------------------------------------------------

OBSERVATION_RECORD_TYPES = ("public", "indoor", "outdoor")
OBSERVATION_SAVE_REASONS = ("auto", "manual", "leave", "pre_restore", "pre_export")
OBSERVATION_TERM_DECISIONS = (
    "keep_current",
    "assign_selected",
    "unassigned",
    "keep_history",
)
OBSERVATION_AI_TASK_TYPES = (
    "game_observation_generate",
    "game_observation_rewrite",
)
OBSERVATION_TARGETS = (
    "observation_goal",
    "observation_process",
    "analysis_evaluation",
    "support_strategy",
)


class LocalObservationCreateIn(BaseModel):
    """Create body: type plus optional initial payload; no ownership fields.

    An omitted ``observation_date`` means today (C18); an explicit ``null``
    keeps the record unassigned without a date (C25). Pydantic's
    ``model_fields_set`` preserves that distinction at the route.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str
    record_type: Literal["public", "indoor", "outdoor"]
    payload: dict[str, Any] | None = None
    observation_date: date | None = None
    term_id: str | None = None


class LocalObservationSaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    payload: dict[str, Any]
    photos: list[dict[str, Any]] | None = None
    save_reason: Literal["auto", "manual", "leave", "pre_restore", "pre_export"] = (
        "manual"
    )
    term_decision: Literal[
        "keep_current", "assign_selected", "unassigned"
    ] | None = None
    selected_term_id: str | None = None


class LocalObservationPhotoCaptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    caption: str | None = None


class LocalObservationPhotoReorderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    asset_ids: list[str]


class LocalObservationPhotoRemoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)


class LocalObservationRestorePreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    source_version: int = Field(..., ge=1, strict=True)
    base_draft_revision: int = Field(..., ge=1, strict=True)
    base_draft_hash: str = Field(..., min_length=64, max_length=64)
    term_decision: Literal[
        "keep_current", "assign_selected", "unassigned", "keep_history"
    ]
    selected_term_id: str | None = None
    use_current_term_name: bool = Field(default=False, strict=True)


class LocalObservationRestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    restore_token: str
    expected_base_revision: int = Field(..., ge=1, strict=True)
    expected_base_hash: str = Field(..., min_length=64, max_length=64)
    term_decision: Literal[
        "keep_current", "assign_selected", "unassigned", "keep_history"
    ]
    selected_term_id: str | None = None
    use_current_term_name: bool = Field(default=False, strict=True)


class LocalObservationAITaskCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    task_type: Literal[
        "game_observation_generate", "game_observation_rewrite"
    ]
    expected_revision: int = Field(..., ge=1, strict=True)
    expected_hash: str = Field(..., min_length=64, max_length=64)
    target: Literal[
        "observation_goal",
        "observation_process",
        "analysis_evaluation",
        "support_strategy",
    ] | None = None
    base_candidate_id: str | None = Field(default=None, min_length=1, max_length=64)
    revision_instruction: str | None = Field(default=None, max_length=500)


class LocalObservationAIAdoptionPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    expected_hash: str = Field(..., min_length=64, max_length=64)
    selected_targets: list[str]
    # #16: the teacher-edited full candidate. Omitted keeps the legacy raw
    # candidate values for older clients, but when present every field is
    # validated against the frozen output contract.
    edited_candidate: dict[str, Any] | None = None


class LocalObservationAIAdoptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    expected_hash: str = Field(..., min_length=64, max_length=64)
    selected_targets: list[str]
    preview_token: str
    review_decision: Literal["adopt_reviewed"] | None = None


class LocalObservationPhotoOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str
    content_hash: str
    format: str
    width: int
    height: int
    orientation: int | None
    sort_order: int
    caption: str | None


class LocalObservationCurrentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_id: str
    revision: int
    payload: dict[str, Any]
    payload_hash: str
    photos: list[LocalObservationPhotoOut]
    current_version: int | None
    latest_version_hash: str | None = None
    created_at: datetime
    updated_at: datetime


class LocalObservationListItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_id: str
    record_type: str
    observation_date: date | None
    start_time: str | None
    end_time: str | None
    term_id: str | None
    term_name: str | None
    school_name: str | None
    class_name: str | None
    observer_name: str | None
    subjects: list[str]
    environment: str | None
    adult_count: int | None
    child_count: int | None
    age_years: int | None
    current_draft_revision: int
    current_version: int | None
    created_at: datetime
    updated_at: datetime


class LocalObservationListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[LocalObservationListItemOut]
    total: int
    offset: int
    limit: int


class LocalObservationSaveOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_id: str
    revision: int
    payload_hash: str
    photos: list[LocalObservationPhotoOut]
    current_version: int | None
    changed: bool
    history_created: bool
    term_warnings: list[str]
    target_hashes: dict[str, str]
    saved_at: datetime


class LocalObservationExportPreviewIn(BaseModel):
    """Explicit cross-page selection: ordered, unique observation ids."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    observation_ids: list[str] = Field(..., min_length=1)


class LocalObservationExportCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    snapshot_id: str
    ack_missing: bool = False
    retry_existing: bool = False


class LocalObservationExportAttemptStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str


class LocalObservationExportAttemptResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["saved", "cancelled", "failed", "indeterminate"]
    byte_size: int | None = Field(default=None, ge=0, strict=True)
    result_hash: str | None = Field(default=None, min_length=64, max_length=64)


# ---------------------------------------------------------------------------
# Q5/Q6 weekly AI (engineering §9)
# ---------------------------------------------------------------------------

WeeklyColumnKey = Literal[
    "key_week_focus",
    "environment_setup",
    "habit_culture",
    "home_cooperation",
]
WeeklyAITarget = Literal[
    "games",
    "key_week_focus",
    "environment_setup",
    "habit_culture",
    "home_cooperation",
    "materials",
]


class WeeklyAIGamesCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_draft_version: int = Field(..., ge=1, strict=True)
    game_scope: str | None = Field(default=None, min_length=1, max_length=20)
    base_candidate_id: str | None = Field(default=None, min_length=1, max_length=64)
    revision_instruction: str | None = Field(default=None, max_length=500)


class WeeklyAIColumnsCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_draft_version: int = Field(..., ge=1, strict=True)
    selected_fields: list[WeeklyColumnKey] = Field(..., min_length=1, max_length=4)
    base_candidate_id: str | None = Field(default=None, min_length=1, max_length=64)
    revision_instruction: str | None = Field(default=None, max_length=500)


class WeeklyAIMaterialsCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_draft_version: int = Field(..., ge=1, strict=True)
    base_candidate_id: str | None = Field(default=None, min_length=1, max_length=64)
    revision_instruction: str | None = Field(default=None, max_length=500)


class WeeklyAICreateTaskOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str
    task_id: str


class WeeklyAICreateDraftOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: int


class WeeklyAICreateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    operation_kind: str
    weekly_plan_id: str
    draft: WeeklyAICreateDraftOut
    tasks: list[WeeklyAICreateTaskOut]
    replayed: bool


class WeeklyAITaskOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    source_kind: str
    source_id: str
    weekly_plan_id: str
    target: str
    game_scope: str | None = None
    task_type: str
    status: str
    reason: str | None = None
    processing_certainty: str
    user_stop_requested: bool
    draft: WeeklyAICreateDraftOut
    input_summary: dict[str, Any]
    execution: LocalAITaskExecutionOut | None = None
    candidate_id: str | None = None
    allowed_actions: list[str]
    retry_requires_ack: bool
    created_at: str | None = None
    updated_at: str | None = None


class WeeklyAITaskListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[WeeklyAITaskOut]
    next_cursor: str | None = None


class WeeklyAICandidateListItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    task_id: str
    target: str
    game_scope: str | None = None
    candidate_hash: str
    eligibility: str
    available_targets: list[str]
    create_operation_id: str | None = None
    source_revision: int | None = None
    created_at: str | None = None


class WeeklyAICandidateListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[WeeklyAICandidateListItemOut]
    next_cursor: str | None = None


class WeeklyAICandidateOut(WeeklyAICandidateListItemOut):
    model_config = ConfigDict(extra="forbid")

    data: dict[str, Any]
    basis: dict[str, Any]
    warnings: list[Any]
    unavailable_inputs: list[Any]


class WeeklyAISelectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    target: WeeklyAITarget
    # #16: optional teacher edit for this selected target. The server keeps
    # source handles and material provenance authoritative; only the shapes
    # accepted by the weekly target contract are applied.
    edit: dict[str, Any] | None = None


class WeeklyAISelectionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    target: WeeklyAITarget


class WeeklyAIAdoptionPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_draft_version: int = Field(..., ge=1, strict=True)
    selections: list[WeeklyAISelectionIn] = Field(..., min_length=1)


class WeeklyAIAdoptionPreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_token: str
    expires_at: datetime
    weekly_plan_id: str
    draft: WeeklyAICreateDraftOut
    selections: list[WeeklyAISelectionOut]
    before: dict[str, Any]
    after: dict[str, Any]
    warnings: list[Any]


class WeeklyAIAdoptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_draft_version: int = Field(..., ge=1, strict=True)
    preview_token: str


class WeeklyAIAdoptionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    request_id: str
    status: str
    weekly_plan_id: str
    draft: dict[str, Any]
    selections: list[WeeklyAISelectionOut]
    changed: bool
    replayed: bool


class WeeklyAIOperationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    operation_kind: str
    status: str
    result: dict[str, Any]
    created_at: str


# ---------------------------------------------------------------------------
# One-to-one listening (L1)
# ---------------------------------------------------------------------------


class LocalListeningCreateIn(BaseModel):
    """Create one record; class/profile are server-derived, never supplied."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    term_id: str
    child_name: str


class LocalListeningRecordPatchIn(BaseModel):
    """Shared-name correction under the same revision/receipt protocol."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    child_name: str


class LocalListeningGroupPatchIn(BaseModel):
    """Only the submitted group fields change; explicit null clears one."""

    model_config = ConfigDict(extra="forbid")

    group_id: str
    work_date: str | None = None
    listening_text: str | None = None


class LocalListeningDomainPatchIn(BaseModel):
    """Partial domain patch; omitted fields and omitted stars stay unchanged."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    observation_date: str | None = None
    adult_count: str | None = None
    child_age: str | None = None
    goal: str | None = None
    observation_area: str | None = None
    overall_evaluation: str | None = None
    support_strategy: str | None = None
    groups: list[LocalListeningGroupPatchIn] | None = None
    evaluation: dict[str, StrictInt | None] | None = None


class LocalListeningReorderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
    group_ids: list[str]


class LocalListeningPhotoRemoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    expected_revision: int = Field(..., ge=1, strict=True)
