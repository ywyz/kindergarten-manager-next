"""Authenticated local proxy for the optional online collaboration service.

The desktop never talks to PostgreSQL and never accepts an arbitrary target.
This module only forwards the fixed collaboration endpoints below to the one
deployment-configured HTTPS origin in ``APP_COLLABORATION_API_ORIGIN``.  The
teacher credential is kept in this process's memory only and is never returned,
logged, written to SQLite, or included in an error message.

The local app middleware already enforces the loopback Host, the exact Origin
for mutating requests and the per-launch ``X-App-Session`` token for every
path below ``/api``.  This router deliberately has no unauthenticated route.
"""

from __future__ import annotations

import datetime as _datetime
import json
import os
import ssl
import sys
import threading
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.local.errors import LocalError
from app.local.library_proxy import LibraryProxyMixin, library_endpoint_allowed

API_PREFIX = "/api/collaboration"
MAX_RESPONSE_BYTES = 2_000_000
MAX_ERROR_BYTES = 65_536
REQUEST_TIMEOUT_SECONDS = 15.0
# The lazy reopen probe runs inside the first status read, so it must fail fast
# when the machine is offline instead of making the page wait a full request.
RESTORE_TIMEOUT_SECONDS = 6.0
_OPERATION_PATH_PREFIX = "/game-config/operations/"
_PROMOTION_OPERATION_PATH_PREFIX = "/me/class/promotion/operations/"
_RESTORE_RETRY_SECONDS = 120.0
# Only a server-confirmed rejection means the sealed bearer is unusable.  Every
# other failure (offline, upstream outage, malformed response) is recoverable.
_RESTORE_FATAL_CODES = frozenset(
    {
        "COLLABORATION_AUTH_FAILED",
        "COLLABORATION_UPSTREAM_INVALID",
    }
)
_WEEKLY_GAME_SLOTS = ("collective_1", "collective_2", "free_choice_1", "focus_area")
_ALLOWED_ENDPOINTS = frozenset(
    {
        ("POST", "/redeem"),
        ("GET", "/me"),
        ("GET", "/classes"),
        ("GET", "/me/class"),
        ("PUT", "/me/class"),
        ("DELETE", "/me/class"),
        ("GET", "/me/class/promotion"),
        ("POST", "/me/class/promotion"),
        ("GET", "/classmates"),
        ("GET", "/game-config"),
        ("PUT", "/game-config"),
        ("POST", "/game-config/preview"),
        ("POST", "/game-config/confirm"),
        # The teacher's own start-over, used only by the local reset flow.
        ("POST", "/me/start-over"),
    }
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TeacherOut(_StrictModel):
    teacher_id: UUID
    display_name: str
    school_id: UUID
    school_name: str


class ClassOut(_StrictModel):
    class_id: UUID
    display_name: str


class MembershipOut(_StrictModel):
    teacher_id: UUID
    school_id: UUID
    class_id: UUID
    class_name: str
    selected_at: datetime


class MembershipEnvelope(_StrictModel):
    membership: MembershipOut | None


class RedeemUpstream(_StrictModel):
    token: str = Field(..., min_length=1, max_length=4096)
    token_id: UUID
    teacher_id: UUID
    teacher_name: str
    school_id: UUID
    school_name: str
    purpose: Literal["join", "recovery"]
    membership: MembershipOut | None


class RedeemIn(_StrictModel):
    code: str = Field(..., min_length=1, max_length=4096)

    @field_validator("code")
    @classmethod
    def _code_shape(cls, value: str) -> str:
        if value != value.strip() or not value:
            raise ValueError("code must not have surrounding whitespace")
        if any(ord(char) < 32 for char in value):
            raise ValueError("code contains control characters")
        return value


class PromotionTerm(_StrictModel):
    term_id: UUID
    name: str = Field(..., min_length=1, max_length=120)
    start_date: date
    end_date: date


class PromotionOverview(_StrictModel):
    class_id: UUID
    class_name: str
    grade: Literal["small", "middle", "large"]
    version: int = Field(..., ge=1)
    terms: list[PromotionTerm] = Field(..., max_length=100)


class PromotionIn(_StrictModel):
    request_id: UUID
    class_id: UUID
    expected_version: int = Field(..., ge=1)
    target_grade: Literal["small", "middle", "large"]
    effective_term_id: UUID


class PromotionResult(_StrictModel):
    request_id: UUID
    class_id: UUID
    class_name: str
    grade: Literal["small", "middle", "large"]
    version: int = Field(..., ge=1)
    effective_term_id: UUID
    replayed: bool = False


class SharedGameItem(_StrictModel):
    name: str = Field(..., min_length=1, max_length=200)
    date: _datetime.date | None = None


class SharedGames(_StrictModel):
    collective_1: SharedGameItem | None = None
    collective_2: SharedGameItem | None = None
    free_choice_1: SharedGameItem | None = None
    focus_area: SharedGameItem | None = None


class SharedDay(_StrictModel):
    date: _datetime.date
    # The committed online wire uses explicit null for a sparse/empty cell.
    # Accept it and present the editor with an empty string.
    morning_talk_topic: str | None = Field(..., max_length=2000)
    group_activity_theme: str | None = Field(..., max_length=2000)

    @field_validator("morning_talk_topic", "group_activity_theme", mode="after")
    @classmethod
    def _null_is_empty(cls, value: str | None) -> str:
        return value or ""


class SharedContent(_StrictModel):
    days: list[SharedDay] = Field(..., max_length=7)
    games: SharedGames


class WeeklyConfirmationOut(_StrictModel):
    confirmation_id: UUID
    confirmation_version: int = Field(..., ge=1)
    version: int = Field(..., ge=1)
    class_id: UUID
    term_id: UUID
    week_start: date
    class_name: str
    grade: Literal["small", "middle", "large"]
    term_name: str
    content: SharedContent
    confirmed_by: str | None
    confirmed_at: datetime


class WeeklySharedOut(_StrictModel):
    class_id: UUID
    term_id: UUID
    week_start: date
    class_name: str
    term_name: str
    version: int = Field(..., ge=0)
    content: SharedContent
    confirmation: WeeklyConfirmationOut | None = None


class WeeklySaveIn(_StrictModel):
    request_id: UUID
    expected_version: int = Field(..., ge=0)
    content: SharedContent


class WeeklySaveOut(WeeklySharedOut):
    request_id: UUID
    replayed: bool = False


class WeeklyConfirmIn(_StrictModel):
    request_id: UUID
    expected_version: int = Field(..., ge=0)


class WeeklyConfirmOut(WeeklyConfirmationOut):
    request_id: UUID
    replayed: bool = False


class WeeklyOperationOut(_StrictModel):
    request_id: UUID
    kind: Literal["save", "confirm"]
    result: WeeklySaveOut | WeeklyConfirmOut


class ClassmateOut(_StrictModel):
    teacher_id: UUID
    display_name: str
    config_version: int
    config_updated_at: datetime | None


class GameLocation(_StrictModel):
    kind: Literal["area", "special_room", "outdoor"]
    name: str = Field(..., min_length=1, max_length=80)
    guidance: str | None = Field(default=None, max_length=2000)


class GameConfigPayload(_StrictModel):
    locations: list[GameLocation]
    game_scope: str | None
    guidance: str | None


class ConfigCurrentOut(_StrictModel):
    class_id: UUID
    config_version: int
    payload: GameConfigPayload


class ConfigSaveOut(_StrictModel):
    request_id: UUID
    class_id: UUID
    config_version: int
    changed: bool
    payload: GameConfigPayload
    replayed: bool = False


class TextFieldDiff(_StrictModel):
    source: str | None
    target: str | None
    changed: bool


class LocationsDiff(_StrictModel):
    source: list[GameLocation]
    target: list[GameLocation]
    changed: bool


class GameConfigDiff(_StrictModel):
    locations: LocationsDiff
    game_scope: TextFieldDiff
    guidance: TextFieldDiff
    changed: bool


class ConfigPreviewOut(_StrictModel):
    request_id: UUID
    preview_token: str
    expires_at: datetime
    class_id: UUID
    source_teacher_id: UUID
    source_teacher_name: str
    source_version: int
    target_version: int
    source_payload: GameConfigPayload
    target_payload: GameConfigPayload
    diff: GameConfigDiff


class ConfigConfirmOut(_StrictModel):
    request_id: UUID
    class_id: UUID
    source_teacher_id: UUID
    source_version: int
    target_version: int
    config_version: int
    changed: bool
    payload: GameConfigPayload
    replayed: bool = False


class OperationOut(_StrictModel):
    request_id: UUID
    kind: Literal["save", "import"]
    result: ConfigSaveOut | ConfigConfirmOut


class StatusOut(_StrictModel):
    configured: bool
    connected: bool
    teacher: TeacherOut | None = None
    message: str | None = None
    origin: str | None = None


class RedeemResultOut(StatusOut):
    purpose: Literal["join", "recovery"]
    membership: MembershipOut | None = None


class RemoveClassOut(_StrictModel):
    removed: bool


class ConnectIn(_StrictModel):
    credential: str = Field(..., min_length=1, max_length=4096)
    expected_teacher_id: UUID | None = None
    expected_school_id: UUID | None = None

    @field_validator("credential")
    @classmethod
    def _credential_shape(cls, value: str) -> str:
        if value != value.strip() or not value:
            raise ValueError("credential must not have surrounding whitespace")
        if any(ord(char) < 32 for char in value):
            raise ValueError("credential contains control characters")
        return value

    @model_validator(mode="after")
    def _binding_pair(self) -> "ConnectIn":
        if (self.expected_teacher_id is None) != (
            self.expected_school_id is None
        ):
            raise ValueError(
                "expected teacher and school must be supplied together"
            )
        return self


class SelectClassIn(_StrictModel):
    class_id: UUID


class ClassGamesChangeIn(_StrictModel):
    kind: Literal["class_games"]
    locations: list[GameLocation] = Field(default_factory=list, max_length=90)
    game_scope: str | None = Field(default=None, max_length=8000)
    guidance: str | None = Field(default=None, max_length=8000)


class SaveGameConfigIn(_StrictModel):
    request_id: UUID
    class_id: UUID
    expected_version: int = Field(..., ge=0, strict=True)
    change: ClassGamesChangeIn


class PreviewImportIn(_StrictModel):
    request_id: UUID
    class_id: UUID
    source_teacher_id: UUID


class ConfirmImportIn(_StrictModel):
    request_id: UUID
    preview_token: str = Field(..., min_length=1, max_length=4096)
    source_teacher_id: UUID
    source_version: int = Field(..., ge=1, strict=True)
    target_version: int = Field(..., ge=0, strict=True)


def _error(
    status_code: int,
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
) -> LocalError:
    error = LocalError(message, details=details)
    error.status_code = status_code
    error.code = code
    return error


def _weekly_path_allowed(method: str, path: str) -> bool:
    parts = path.strip("/").split("/")
    if len(parts) < 5 or parts[0] != "classes" or parts[2] != "weekly":
        return False
    try:
        UUID(parts[1])
        UUID(parts[3])
        date.fromisoformat(parts[4])
    except (ValueError, TypeError):
        return False
    suffix = parts[5:]
    if not suffix:
        return method == "GET"
    if len(suffix) == 1 and suffix[0] in ("save", "confirm"):
        return method == "POST"
    if len(suffix) == 2 and suffix[0] in ("confirmations", "operations"):
        try:
            UUID(suffix[1])
        except (ValueError, TypeError):
            return False
        return method == "GET"
    return False


def _endpoint_allowed(method: str, path: str) -> bool:
    if (method, path) in _ALLOWED_ENDPOINTS:
        return True
    # The start-over completion receipt is read with its single-purpose token in
    # a request header; only the GET of that exact shape is allowed.
    if method == "GET" and path.startswith("/start-over/"):
        try:
            UUID(path[len("/start-over/"):])
        except (ValueError, TypeError):
            return False
        return True
    if _weekly_path_allowed(method, path):
        return True
    if library_endpoint_allowed(method, path):
        return True
    if method != "GET":
        return False
    for prefix in (_OPERATION_PATH_PREFIX, _PROMOTION_OPERATION_PATH_PREFIX):
        if path.startswith(prefix):
            try:
                UUID(path[len(prefix):])
            except (ValueError, TypeError):
                return False
            return True
    return False


def _now() -> float:
    """Monotonic seconds, used only for the lazy-restore retry cooldown."""
    import time

    return time.monotonic()


def _not_configured() -> LocalError:
    return _error(
        503,
        "COLLABORATION_NOT_CONFIGURED",
        "未配置在线协作服务地址，请联系部署方",
    )


def _not_connected() -> LocalError:
    return _error(
        409,
        "COLLABORATION_NOT_CONNECTED",
        "尚未连接在线协作，请先输入部署方提供的登录凭据",
    )


def _session_changed() -> LocalError:
    return _error(
        409,
        "COLLABORATION_SESSION_CHANGED",
        "在线协作连接已变化，请重新连接并核对原请求回执",
    )


def _recovery_identity_mismatch() -> LocalError:
    return _error(
        409,
        "COLLABORATION_RECOVERY_IDENTITY_MISMATCH",
        "该凭据不属于待核对的原在线账号，未建立会话",
    )


def _auth_failed() -> LocalError:
    return _error(
        401,
        "COLLABORATION_AUTH_FAILED",
        "在线协作凭据无效或已过期，请重新连接",
    )


def _network_failed() -> LocalError:
    return _error(
        503,
        "COLLABORATION_NETWORK_UNAVAILABLE",
        "无法连接在线协作服务，请检查网络后重试",
    )


def _upstream_invalid() -> LocalError:
    return _error(
        502,
        "COLLABORATION_UPSTREAM_INVALID",
        "在线协作服务返回了无法识别的结果，请稍后重试",
    )


def _upstream_unavailable() -> LocalError:
    return _error(
        503,
        "COLLABORATION_UPSTREAM_UNAVAILABLE",
        "在线协作服务暂时不可用，请稍后重试",
    )


def _upstream_redirect() -> LocalError:
    return _error(
        502,
        "COLLABORATION_UPSTREAM_REDIRECT",
        "在线协作服务返回了不允许的跳转，已停止转发",
    )


_UPSTREAM_ERRORS: dict[str, tuple[int, str, str]] = {
    "CLASS_NOT_FOUND": (
        404,
        "COLLABORATION_CLASS_NOT_FOUND",
        "当前园所中没有该班级",
    ),
    "CLASS_NOT_SELECTED": (
        409,
        "COLLABORATION_CLASS_NOT_SELECTED",
        "请先在在线协作中选择班级",
    ),
    "SOURCE_NOT_AVAILABLE": (
        404,
        "COLLABORATION_SOURCE_NOT_AVAILABLE",
        "该教师当前不是你的同班教师",
    ),
    "SOURCE_CONFIG_MISSING": (
        409,
        "COLLABORATION_SOURCE_CONFIG_MISSING",
        "对方尚未保存可带入的班级游戏配置",
    ),
    "PREVIEW_INVALID": (
        409,
        "COLLABORATION_PREVIEW_INVALID",
        "预览已失效，请重新预览",
    ),
    "PREVIEW_EXPIRED": (
        409,
        "COLLABORATION_PREVIEW_EXPIRED",
        "预览已过期，请重新预览",
    ),
    "PREVIEW_BINDING_MISMATCH": (
        409,
        "COLLABORATION_PREVIEW_BINDING_MISMATCH",
        "确认内容与预览不一致，请重新预览",
    ),
    "SOURCE_VERSION_CHANGED": (
        409,
        "COLLABORATION_SOURCE_VERSION_CHANGED",
        "对方配置已变化，请重新读取并预览",
    ),
    "TARGET_VERSION_CHANGED": (
        409,
        "COLLABORATION_TARGET_VERSION_CHANGED",
        "你的在线配置已变化，请重新读取后再操作",
    ),
    "MEMBERSHIP_CHANGED": (
        409,
        "COLLABORATION_MEMBERSHIP_CHANGED",
        "当前班级或同班关系已变化，请重新读取并预览",
    ),
    "REQUEST_CONFLICT": (
        409,
        "COLLABORATION_REQUEST_CONFLICT",
        "同一请求 ID 已在处理其他内容，原请求不会被替换",
    ),
    "INVALID_CLASS_GAMES": (
        422,
        "COLLABORATION_INVALID_CLASS_GAMES",
        "班级游戏配置不合法",
    ),
    "REDEEM_CODE_INVALID": (
        400,
        "COLLABORATION_REDEEM_CODE_INVALID",
        "兑换码无效或已使用，请向管理员确认",
    ),
    "TEACHER_INACTIVE": (
        409,
        "COLLABORATION_TEACHER_INACTIVE",
        "该在线教师已停用，不能兑换",
    ),
    "LIBRARY_ACTIVITY_INVALID": (
        422,
        "COLLABORATION_LIBRARY_ACTIVITY_INVALID",
        "分享的园本活动内容不合法",
    ),
    "LIBRARY_ACTIVITY_NOT_FOUND": (
        404,
        "COLLABORATION_LIBRARY_ACTIVITY_NOT_FOUND",
        "没有找到该园本活动",
    ),
    "LIBRARY_VERSION_NOT_FOUND": (
        404,
        "COLLABORATION_LIBRARY_VERSION_NOT_FOUND",
        "没有找到该活动版本",
    ),
    "LIBRARY_VERSION_CONFLICT": (
        409,
        "COLLABORATION_LIBRARY_VERSION_CONFLICT",
        "该园本活动已有新版本，请刷新后重试",
    ),
    "LIBRARY_NOT_AUTHOR": (
        403,
        "COLLABORATION_LIBRARY_NOT_AUTHOR",
        "只有作者本人可以发布或修订该活动",
    ),
    "LIBRARY_ACTIVITY_WITHDRAWN": (
        409,
        "COLLABORATION_LIBRARY_ACTIVITY_WITHDRAWN",
        "该活动已撤回，不能继续修订",
    ),
}


def _safe_upstream_error(
    code: str | None,
    details: dict[str, Any] | None,
    http_status: int,
) -> LocalError:
    if code == "AUTH_REQUIRED":
        return _auth_failed()
    spec = _UPSTREAM_ERRORS.get(code or "")
    if spec is None:
        fallback = {
            400: (
                "COLLABORATION_INVALID_REQUEST",
                "在线协作请求无效",
            ),
            404: (
                "COLLABORATION_UPSTREAM_NOT_FOUND",
                "在线协作资源不存在",
            ),
            409: (
                "COLLABORATION_CONFLICT",
                "在线协作状态已变化，请重新读取",
            ),
            422: (
                "COLLABORATION_INVALID_REQUEST",
                "在线协作请求参数不合法",
            ),
        }.get(http_status)
        if fallback is None:
            return _upstream_unavailable()
        return _error(http_status, fallback[0], fallback[1])
    status_code, local_code, message = spec
    safe_details: dict[str, Any] = {}
    if details is not None:
        for key in (
            "current_source_version",
            "current_target_version",
            "current_version_no",
        ):
            value = details.get(key)
            if type(value) is int and 0 <= value <= 2_147_483_647:
                safe_details[key] = value
    return _error(
        status_code,
        local_code,
        message,
        details=safe_details or None,
    )


def _redeem_service_error(origin: str | None) -> LocalError:
    """Name the configured service without retrying the code elsewhere.

    The server deliberately collapses unknown, used, expired and
    school/teacher-mismatched codes.  The local proxy adds only the public
    origin it is configured for, so a teacher can tell whether the admin
    issued the code on the stable or preview service without ever sending the
    same code to the other service.
    """
    service = origin or "当前在线服务"
    return _error(
        400,
        "COLLABORATION_REDEEM_CODE_INVALID",
        f"兑换码无效、已使用、已过期，或不是当前在线协作服务（{service}）签发的。"
        "首次加入码和换机恢复码只在签发它们的同一服务有效；"
        "正式版与预览版可能连接同一服务，也可能分开部署；"
        "请核对当前服务地址与管理员签发地址是否一致。"
        "请让管理员在当前服务的 /admin 重新签发，不要在其他服务重复试码。",
    )


class ResetProtectionError(LocalError):
    """An explicit refusal of the old reset, never an ambiguous lost reply."""


_RESET_REFUSALS = {
    (409, "GARDEN_LINKED"):
        "已关联园所个人档案，无法通过旧版重新开始。本机数据未删除，请联系园方管理员。",
    (503, "GARDEN_PROTECTION_UNAVAILABLE"):
        "园所档案保护暂时无法核验，已停止重新开始。本机数据未删除，请保留原档案并联系园方管理员。",
    (409, "GARDEN_GENERATION_MISMATCH"):
        "园所档案保护信息不一致，已停止重新开始。本机数据未删除，请保留原档案并联系园方管理员。",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        # Returning None makes urllib stop at the 3xx response instead of
        # following an untrusted Location header.
        return None


_SSL_CONTEXT = ssl.create_default_context()
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _NoRedirect(),
    urllib.request.HTTPSHandler(context=_SSL_CONTEXT),
)


class CollaborationProxy(LibraryProxyMixin):
    """Process-memory session plus a fixed, allowlisted HTTPS client.

    The bearer stays memory-only for every request.  When ``remembered_store``
    is supplied (desktop default), a successful connect/redeem also seals the
    bearer for *this* archive and origin with Windows DPAPI in its own
    credential store, so reopening the same archive can re-verify ``/me`` once
    instead of showing "not connected".  That file is never the source of a
    session on its own: only a server-confirmed identity installs a session.
    """

    def __init__(
        self,
        origin: str | None,
        *,
        remembered_store_factory: (
            Callable[[str], Any] | None
        ) = None,
    ) -> None:
        self._lock = threading.RLock()
        self._generation = 0
        self._token: str | None = None
        self._teacher: TeacherOut | None = None
        (
            self._origin,
            self._configuration_code,
            self._configuration_error,
        ) = _normalize_origin(origin)
        self._remembered_store_factory = remembered_store_factory
        # The first usable status read re-verifies the remembered bearer with
        # ``/me``.  One attempt per session generation; a transient network
        # failure keeps the sealed file and allows a later read after a short
        # cooldown, while a definite rejection clears it.
        self._restore_epoch = -1
        self._restore_busy = False
        # ``inf`` means "no retry scheduled": an unremembered/complete state
        # stays cheap, and only a transient failure sets a finite retry time.
        self._restore_retry_at = float("inf")
        # Display-only explanation while the remembered sign-in waits for the
        # service (never a claim of being connected).
        self._restore_note: str | None = None
        # A lazy restore is only allowed while no explicit disconnect/expiry
        # has happened in this process.  A clear that fails leaves a file
        # behind, but this flag still stops the same process from reviving it.
        self._restore_allowed = True
        # True while the current generation must not leave a remembered file:
        # an in-flight ``save`` that started before a disconnect/replacement
        # removes what it wrote instead of resurrecting the old account.
        self._remember_revoked = False
        # Serializes the (blocking) save/clear sequence so a slow save cannot
        # interleave with a clear from another generation.
        self._remember_lock = threading.Lock()

    def status(self) -> StatusOut:
        with self._lock:
            if self._origin is None:
                return StatusOut(
                    configured=False,
                    connected=False,
                    teacher=None,
                    message=self._configuration_error,
                    origin=None,
                )
            needs_restore = (
                self._token is None
                and self._restore_allowed
                and self._remembered_store_factory is not None
                and not self._restore_busy
                and (
                    self._restore_epoch != self._generation
                    or self._restore_retry_at <= _now()
                )
            )
        if needs_restore:
            self._restore_remembered()
        with self._lock:
            if self._origin is None:
                return StatusOut(
                    configured=False,
                    connected=False,
                    teacher=None,
                    message=self._configuration_error,
                    origin=None,
                )
            return StatusOut(
                configured=True,
                connected=self._token is not None,
                teacher=self._teacher,
                message=(
                    None
                    if self._token is not None
                    else self._restore_note or "尚未连接在线协作"
                ),
                origin=self._origin,
            )

    def _remembered_store(self) -> Any:
        factory = self._remembered_store_factory
        if factory is None or self._origin is None:
            return None
        try:
            return factory(self._origin)
        except Exception:  # noqa: BLE001 - remembering is never a gate
            return None

    def _remember(self, generation: int, token: str, teacher: TeacherOut) -> None:
        """Best-effort sealed copy, scoped to the connect that produced it.

        The write can block (DPAPI + fsync).  A disconnect, replacement,
        invalidation or start-over that lands meanwhile bumps the generation
        and sets the revocation flag, so this method removes whatever it wrote
        instead of resurrecting an account the teacher just ended.  A slow
        save therefore can never leave a reopenable file for a closed session.
        """
        store = self._remembered_store()
        if store is None:
            return
        with self._remember_lock:
            with self._lock:
                if generation != self._generation or self._remember_revoked:
                    return
            try:
                store.save(
                    token=token,
                    teacher_id=str(teacher.teacher_id),
                    school_id=str(teacher.school_id),
                    teacher_name=teacher.display_name,
                    school_name=teacher.school_name,
                )
            except Exception:  # noqa: BLE001 - the session already succeeded
                return
            with self._lock:
                revoked = (
                    generation != self._generation or self._remember_revoked
                )
            if revoked:
                # Someone ended/replaced this session while the save was in
                # flight; the just-written file is not allowed to survive.
                try:
                    store.clear()
                except Exception:  # noqa: BLE001 - clear is retried on next end
                    pass

    def _forget(self) -> None:
        """Remove this archive/origin file and forbid restoring it in-process.

        Called for explicit disconnect, start-over, invalidation and every new
        connect/redeem decision.  The in-process prohibition is set even when
        the file cannot be removed right now, so an explicit disconnect is
        never immediately undone by the lazy restore.
        """
        with self._lock:
            self._remember_revoked = True
            self._restore_allowed = False
            self._restore_note = None
            self._restore_retry_at = float("inf")
            generation = self._generation
        self._clear_for_generation(generation)

    def _clear_for_generation(self, generation: int) -> None:
        """Clear the sealed file only if ``generation`` still owns this proxy.

        The clear can block (DPAPI + delete).  A disconnect, start-over,
        invalidation or replacement that lands meanwhile bumps the generation,
        so waiting here and deleting blindly would wipe a credential a newer
        connect just wrote.  Cancel instead; the newer owner is authoritative.
        """
        store = self._remembered_store()
        if store is None:
            return
        with self._remember_lock:
            with self._lock:
                if generation != self._generation:
                    return
            try:
                store.clear()
            except Exception:  # noqa: BLE001 - clearing is best effort
                pass

    def _restore_remembered(self) -> None:
        """Re-verify a remembered bearer with ``/me`` at most once per session.

        Only a server-confirmed identity installs a session; the file itself is
        never trusted as proof.  Every state change is generation-checked, so a
        late failure/mismatch from an old attempt can never clear a file a
        newer explicit connect just wrote.  A transient failure keeps the file
        for a later retry; an absent file is not retried at all.
        """
        with self._lock:
            if (
                not self._restore_allowed
                or self._restore_busy
                or self._token is not None
            ):
                return
        store = self._remembered_store()
        if store is None:
            return
        with self._lock:
            if (
                not self._restore_allowed
                or self._restore_busy
                or self._token is not None
            ):
                return
            epoch = self._generation
            self._restore_busy = True
            self._restore_epoch = epoch
        retry = False
        try:
            try:
                remembered = store.load()
            except Exception:  # noqa: BLE001 - unreadable is "not remembered"
                remembered = None
            if remembered is None:
                # Nothing stored: this is a final answer, not a transient
                # failure, so no cooldown retry is scheduled.
                with self._lock:
                    self._restore_note = None
                return
            try:
                payload = self._send(
                    epoch,
                    remembered.token,
                    "GET",
                    "/me",
                    None,
                    timeout_seconds=RESTORE_TIMEOUT_SECONDS,
                )
                teacher = self._validate(epoch, TeacherOut, payload)
            except LocalError as exc:
                # A definite rejection removes the unusable file.  Anything else
                # (offline, upstream outage, unexplained status) is treated as
                # recoverable: the sealed file stays and a later read or the
                # next launch may still restore it.
                if exc.code in _RESTORE_FATAL_CODES:
                    self._discard_if_current(epoch)
                else:
                    retry = True
                    with self._lock:
                        if epoch == self._generation:
                            self._restore_note = (
                                "本机已记住在线账号，但暂时无法连接；"
                                "网络恢复后会自动重新核实，无需重新兑换"
                            )
                return
            if (
                str(teacher.teacher_id) != remembered.teacher_id
                or str(teacher.school_id) != remembered.school_id
            ):
                # The sealed identity does not describe this service account;
                # it is not safe to present or retry.
                self._discard_if_current(epoch)
                return
            with self._lock:
                if (
                    epoch != self._generation
                    or self._token is not None
                    or not self._restore_allowed
                ):
                    # A concurrent connect/disconnect already moved on; never
                    # let a stale restore overwrite a newer explicit choice.
                    return
                self._token = remembered.token
                self._teacher = teacher
                self._restore_note = None
        finally:
            with self._lock:
                self._restore_busy = False
                if retry:
                    self._restore_retry_at = _now() + _RESTORE_RETRY_SECONDS

    def _discard_if_current(self, epoch: int) -> None:
        """Clear the sealed file only if this attempt still owns the session."""
        with self._lock:
            if (
                epoch != self._generation
                or self._token is not None
                or not self._restore_allowed
            ):
                return
            self._restore_note = None
            self._remember_revoked = True
        store = self._remembered_store()
        if store is None:
            return
        with self._remember_lock:
            with self._lock:
                if (
                    epoch != self._generation
                    or self._token is not None
                    or not self._restore_allowed
                ):
                    return
            try:
                store.clear()
            except Exception:  # noqa: BLE001 - retried on the next end
                pass

    def connect(
        self,
        credential: str,
        expected_teacher_id: UUID | None = None,
        expected_school_id: UUID | None = None,
    ) -> StatusOut:
        self._require_configured()
        generation = self._begin_connect()
        payload = self._send(
            generation,
            credential,
            "GET",
            "/me",
            None,
        )
        teacher = self._validate(generation, TeacherOut, payload)
        if expected_teacher_id is not None and (
            teacher.teacher_id != expected_teacher_id
            or teacher.school_id != expected_school_id
        ):
            # _begin_connect already cleared the old session, and this
            # candidate session is deliberately not installed.  No wrong
            # teacher is exposed and no disconnect race exists.
            raise _recovery_identity_mismatch()
        with self._lock:
            if generation != self._generation:
                raise _session_changed()
            self._token = credential
            self._teacher = teacher
            self._restore_epoch = generation
            self._restore_allowed = True
            self._remember_revoked = False
        self._remember(generation, credential, teacher)
        return StatusOut(
            configured=True,
            connected=True,
            teacher=teacher,
            message=None,
            origin=self._origin,
        )

    def redeem(self, code: str) -> RedeemResultOut:
        """Exchange a one-time code and install the resulting teacher session.

        The upstream plaintext bearer never reaches the renderer.  The returned
        identity is checked against ``/me`` inside the same connection
        generation before the local process installs it.
        """
        self._require_configured()
        generation = self._begin_connect()
        try:
            payload = self._send(
                generation,
                None,
                "POST",
                "/redeem",
                {"code": code},
            )
        except LocalError as exc:
            if getattr(exc, "code", None) == "COLLABORATION_REDEEM_CODE_INVALID":
                raise _redeem_service_error(self._origin) from None
            raise
        redeemed = self._validate(generation, RedeemUpstream, payload)
        me_payload = self._send(generation, redeemed.token, "GET", "/me", None)
        teacher = self._validate(generation, TeacherOut, me_payload)
        if (
            teacher.teacher_id != redeemed.teacher_id
            or teacher.school_id != redeemed.school_id
            or teacher.display_name != redeemed.teacher_name
            or teacher.school_name != redeemed.school_name
        ):
            raise _upstream_invalid()
        membership = redeemed.membership if redeemed.purpose == "recovery" else None
        if membership is not None and (
            membership.teacher_id != teacher.teacher_id
            or membership.school_id != teacher.school_id
        ):
            raise _upstream_invalid()
        with self._lock:
            if generation != self._generation:
                raise _session_changed()
            self._token = redeemed.token
            self._teacher = teacher
            self._restore_epoch = generation
            self._restore_allowed = True
            self._remember_revoked = False
        self._remember(generation, redeemed.token, teacher)
        message = (
            "已恢复在线身份并读取仍有效的原班级"
            if redeemed.purpose == "recovery" and membership is not None
            else "已恢复在线身份，但服务端没有仍有效的原班级；请明确选择班级"
            if redeemed.purpose == "recovery"
            else "已确认在线教师与园所；请从本园班级目录选择班级"
        )
        return RedeemResultOut(
            configured=True,
            connected=True,
            teacher=teacher,
            message=message,
            origin=self._origin,
            purpose=redeemed.purpose,
            membership=membership,
        )

    def disconnect(self) -> StatusOut:
        # An explicit disconnect is a definite "do not reconnect for me".  The
        # generation bump and the in-process prohibition happen first; a slow
        # in-flight save from the old generation then cleans up after itself,
        # and a failed clear can still never be revived in this process.
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._token = None
            self._teacher = None
            self._restore_epoch = generation
            self._remember_revoked = True
            self._restore_allowed = False
            self._restore_note = None
            self._restore_retry_at = float("inf")
        # Only this generation may clear; a bounded wait must never delete a
        # credential that a newer connect wrote after us.
        self._clear_for_generation(generation)
        return self.status()

    def start_over(self, request_id: str, verify_token: str) -> dict:
        """End this teacher's online session and release her service-side links.

        Calls the authenticated ``/me/start-over`` route, which revokes every
        token, removes her private membership/config/receipts, detaches authorship
        and clears the share key while keeping shared bodies and other teachers'
        rows.

        The reset revokes this very session, so a lost response leaves the next
        call answering 401 — which proves nothing.  ``verify_token`` is a
        single-purpose secret the caller already persisted locally and sent in a
        request header (never the URL); on failure the completion receipt is read
        back with it, so a committed reset can still be proven and the local reset
        can finish.
        """
        generation, token = self._require_session()
        private_headers = {
            "X-KGM-Start-Over-Request": request_id,
            "X-KGM-Start-Over-Verify": verify_token,
        }
        try:
            payload = self._send(
                generation,
                token,
                "POST",
                "/me/start-over",
                {},
                extra_headers=private_headers,
            )
        except ResetProtectionError:
            raise
        except Exception:  # noqa: BLE001 - the response may be lost
            proven = self.read_start_over_receipt(request_id, verify_token)
            if proven is None:
                raise
            payload = proven
        ended = False
        with self._lock:
            if generation == self._generation:
                self._generation += 1
                self._token = None
                self._teacher = None
                self._restore_epoch = self._generation
                self._remember_revoked = True
                self._restore_allowed = False
                self._restore_note = None
                self._restore_retry_at = float("inf")
                generation = self._generation
                ended = True
        if ended:
            self._clear_for_generation(generation)
        return dict(payload or {})

    @staticmethod
    def read_start_over_receipt(request_id: str, verify_token: str) -> dict | None:
        """Read the completion receipt with the single-purpose token.

        This route needs no teacher session (the reset revoked it), so it works
        after a restart too.  The token travels in a header, never the URL.  A
        wrong token, unknown request or another teacher's receipt answers 404,
        which this returns as None.
        """
        # Resolve the origin exactly as the live proxy does (packaged release
        # origin first, then the environment), so the proof works in a signed
        # package too — not only where the env var happens to be set.
        _packaged, origin, _code, _message = _packaged_collaboration_origin()
        if origin is None:
            env_origin, _c, _m = _normalize_origin(
                os.environ.get("APP_COLLABORATION_API_ORIGIN")
            )
            if env_origin is None:
                return None
            origin = env_origin
        try:
            body = CollaborationProxy(origin)._send(
                0,
                None,
                "GET",
                f"/start-over/{request_id}",
                None,
                extra_headers={"X-KGM-Start-Over-Verify": verify_token},
            )
        except Exception:  # noqa: BLE001 - no proof available
            return None
        return dict(body) if isinstance(body, dict) else None

    def classes(self) -> list[ClassOut]:
        generation, token = self._require_session()
        payload = self._send(generation, token, "GET", "/classes", None)
        return self._validate_list(generation, ClassOut, payload)

    def membership(self) -> MembershipOut | None:
        generation, token = self._require_session()
        payload = self._send(generation, token, "GET", "/me/class", None)
        if payload is None:
            return None
        return self._validate(generation, MembershipOut, payload)

    def select_class(self, class_id: UUID) -> MembershipOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "PUT",
            "/me/class",
            SelectClassIn(class_id=class_id).model_dump(mode="json"),
        )
        return self._validate(generation, MembershipOut, payload)

    def leave_class(self) -> None:
        generation, token = self._require_session()
        self._send(generation, token, "DELETE", "/me/class", None)

    def classmates(self) -> list[ClassmateOut]:
        generation, token = self._require_session()
        payload = self._send(generation, token, "GET", "/classmates", None)
        return self._validate_list(generation, ClassmateOut, payload)

    def own_config(self) -> ConfigCurrentOut:
        generation, token = self._require_session()
        payload = self._send(generation, token, "GET", "/game-config", None)
        return self._validate(generation, ConfigCurrentOut, payload)

    def save_config(self, data: SaveGameConfigIn) -> ConfigSaveOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "PUT",
            "/game-config",
            data.model_dump(mode="json"),
        )
        return self._validate(generation, ConfigSaveOut, payload)

    def preview_import(self, data: PreviewImportIn) -> ConfigPreviewOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "POST",
            "/game-config/preview",
            data.model_dump(mode="json"),
        )
        return self._validate(generation, ConfigPreviewOut, payload)

    def confirm_import(self, data: ConfirmImportIn) -> ConfigConfirmOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "POST",
            "/game-config/confirm",
            data.model_dump(mode="json"),
        )
        return self._validate(generation, ConfigConfirmOut, payload)

    def operation(self, request_id: UUID) -> OperationOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "GET",
            f"/game-config/operations/{request_id}",
            None,
        )
        return self._validate(generation, OperationOut, payload)

    def promotion(self) -> PromotionOverview:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "GET",
            "/me/class/promotion",
            None,
        )
        return self._validate(generation, PromotionOverview, payload)

    def promote(self, data: PromotionIn) -> PromotionResult:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "POST",
            "/me/class/promotion",
            data.model_dump(mode="json"),
        )
        return self._validate(generation, PromotionResult, payload)

    def promotion_operation(self, request_id: UUID) -> PromotionResult:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "GET",
            f"/me/class/promotion/operations/{request_id}",
            None,
        )
        return self._validate(generation, PromotionResult, payload)

    @staticmethod
    def _weekly_path(
        class_id: UUID,
        term_id: UUID,
        week_start: date,
        suffix: str = "",
    ) -> str:
        base = f"/classes/{class_id}/weekly/{term_id}/{week_start.isoformat()}"
        return f"{base}{suffix}"

    def weekly(
        self, class_id: UUID, term_id: UUID, week_start: date
    ) -> WeeklySharedOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "GET",
            self._weekly_path(class_id, term_id, week_start),
            None,
        )
        return self._validate(generation, WeeklySharedOut, payload)

    def save_weekly(
        self,
        class_id: UUID,
        term_id: UUID,
        week_start: date,
        data: WeeklySaveIn,
    ) -> WeeklySaveOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "POST",
            self._weekly_path(class_id, term_id, week_start, "/save"),
            data.model_dump(mode="json"),
        )
        return self._validate(generation, WeeklySaveOut, payload)

    def confirm_weekly(
        self,
        class_id: UUID,
        term_id: UUID,
        week_start: date,
        data: WeeklyConfirmIn,
    ) -> WeeklyConfirmOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "POST",
            self._weekly_path(class_id, term_id, week_start, "/confirm"),
            data.model_dump(mode="json"),
        )
        return self._validate(generation, WeeklyConfirmOut, payload)

    def weekly_operation(
        self,
        class_id: UUID,
        term_id: UUID,
        week_start: date,
        request_id: UUID,
    ) -> WeeklyOperationOut:
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "GET",
            self._weekly_path(
                class_id, term_id, week_start, f"/operations/{request_id}"
            ),
            None,
        )
        return self._validate(generation, WeeklyOperationOut, payload)

    def weekly_confirmation(
        self,
        class_id: UUID,
        term_id: UUID,
        week_start: date,
        confirmation_id: UUID,
    ) -> dict[str, Any]:
        """Read one frozen confirmation for the local Word route.

        The caller receives only the sanitized confirmation shape; the teacher
        bearer and upstream headers never leave this process.
        """
        generation, token = self._require_session()
        payload = self._send(
            generation,
            token,
            "GET",
            self._weekly_path(
                class_id,
                term_id,
                week_start,
                f"/confirmations/{confirmation_id}",
            ),
            None,
        )
        value = self._validate(generation, WeeklyConfirmationOut, payload)
        return value.model_dump(mode="json")

    def _require_configured(self) -> None:
        if self._origin is None:
            raise _error(
                503,
                self._configuration_code or "COLLABORATION_NOT_CONFIGURED",
                self._configuration_error or "未配置在线协作服务地址，请联系部署方",
            )

    def _require_session(self) -> tuple[int, str]:
        with self._lock:
            self._require_configured()
            if self._token is None:
                raise _not_connected()
            return self._generation, self._token

    def _begin_connect(self) -> int:
        # Every explicit connect/redeem is a new identity decision.  The
        # generation is captured *inside* this first lock and never re-read
        # afterwards: waiting on a blocking clear must not let this old request
        # borrow a newer generation (e.g. after a concurrent disconnect) and
        # then install a session or reset the newer state.
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._token = None
            self._teacher = None
            self._restore_epoch = generation
            self._restore_note = None
            self._restore_retry_at = float("inf")
            # Until this exact connect completes, nothing may be restored and
            # an in-flight save from the previous session must clean up.
            self._remember_revoked = True
            self._restore_allowed = False
        self._clear_for_generation(generation)
        with self._lock:
            if generation != self._generation:
                # The clear may have blocked while a newer connect/disconnect
                # ran; this request is stale and must not reset newer state.
                raise _session_changed()
            # Safe to allow restoring again: this generation's old file was
            # just removed and only a confirmed save from this same connect can
            # provide a new one.
            self._remember_revoked = False
            self._restore_allowed = True
            return generation

    def _ensure_current(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation:
                raise _session_changed()

    def _invalidate(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation:
                return
            self._generation += 1
            generation = self._generation
            self._token = None
            self._teacher = None
            self._restore_epoch = generation
            self._remember_revoked = True
            self._restore_allowed = False
            self._restore_note = None
            self._restore_retry_at = float("inf")
        # The service rejected this bearer: it must not be retried on the next
        # launch either, and an in-flight save from the old generation removes
        # whatever it wrote.  A clear that waited past a newer connect cancels
        # instead of deleting that newer credential.
        self._clear_for_generation(generation)

    def _validate(
        self, generation: int, model: type[BaseModel], payload: Any
    ) -> Any:
        self._ensure_current(generation)
        if not isinstance(payload, dict):
            raise _upstream_invalid()
        try:
            value = model.model_validate(payload)
        except ValidationError:
            raise _upstream_invalid() from None
        self._ensure_current(generation)
        return value

    def _validate_list(
        self, generation: int, model: type[BaseModel], payload: Any
    ) -> list[Any]:
        self._ensure_current(generation)
        if not isinstance(payload, list):
            raise _upstream_invalid()
        values: list[Any] = []
        try:
            for item in payload:
                if not isinstance(item, dict):
                    raise _upstream_invalid()
                values.append(model.model_validate(item))
        except ValidationError:
            raise _upstream_invalid() from None
        self._ensure_current(generation)
        return values

    def _send(
        self,
        generation: int,
        token: str | None,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        *,
        extra_headers: dict[str, str] | None = None,
        timeout_seconds: float | None = None,
    ) -> Any:
        self._require_configured()
        assert self._origin is not None
        if not _endpoint_allowed(method, path):
            raise _error(
                500,
                "COLLABORATION_PROXY_ENDPOINT",
                "本地在线协作代理拒绝了未登记的在线接口",
            )
        body = (
            None
            if payload is None
            else json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "KGM-Desktop-Collaboration/1",
        }
        if extra_headers:
            # Private per-request values travel in headers so they never reach a
            # request line or an access log.
            headers.update(extra_headers)
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"{self._origin}{API_PREFIX}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        self._ensure_current(generation)
        timeout = (
            REQUEST_TIMEOUT_SECONDS
            if timeout_seconds is None
            else timeout_seconds
        )
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                self._ensure_current(generation)
                status_code = response.status
                content_type = response.headers.get_content_type()
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            self._ensure_current(generation)
            self._raise_http_error(
                exc, generation, reset=(method == "POST" and path == "/me/start-over")
            )
            raise AssertionError("unreachable")
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError):
            self._ensure_current(generation)
            raise _network_failed() from None

        self._ensure_current(generation)
        if status_code == 204:
            return None
        if not 200 <= status_code < 300:
            raise _upstream_unavailable()
        if content_type != "application/json":
            raise _upstream_invalid()
        if len(raw) > MAX_RESPONSE_BYTES:
            raise _upstream_invalid()
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _upstream_invalid() from None

    def _raise_http_error(
        self, exc: urllib.error.HTTPError, generation: int, *, reset: bool = False
    ) -> None:
        try:
            if 300 <= exc.code < 400:
                raise _upstream_redirect() from None
            if exc.code == 401:
                self._invalidate(generation)
                raise _auth_failed() from None
            if exc.code in (400, 403, 404, 409, 422) or (reset and exc.code == 503):
                code, details = _read_upstream_error(exc)
                message = _RESET_REFUSALS.get((exc.code, code)) if reset else None
                if message and code:
                    refusal = ResetProtectionError(message)
                    refusal.status_code = exc.code
                    refusal.code = code
                    raise refusal from None
                if exc.code == 503:
                    raise _upstream_unavailable() from None
                if code == "AUTH_REQUIRED":
                    self._invalidate(generation)
                if exc.code == 403 and code not in _UPSTREAM_ERRORS:
                    raise _error(
                        403,
                        "COLLABORATION_FORBIDDEN",
                        "在线协作服务拒绝了该操作",
                    ) from None
                raise _safe_upstream_error(code, details, exc.code) from None
            raise _upstream_unavailable() from None
        finally:
            try:
                exc.close()
            except OSError:
                pass


def _read_upstream_error(
    exc: urllib.error.HTTPError,
) -> tuple[str | None, dict[str, Any] | None]:
    try:
        try:
            raw = exc.read(MAX_ERROR_BYTES + 1)
        finally:
            exc.close()
        if len(raw) > MAX_ERROR_BYTES:
            return None, None
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return None, None
        error = payload.get("error")
        if not isinstance(error, dict):
            return None, None
        code = error.get("code")
        details = error.get("details")
        if not isinstance(code, str):
            code = None
        if not isinstance(details, dict):
            details = None
        return code, details
    except Exception:
        # Never let an untrusted error body escape as text or break the
        # sanitized mapping above.
        return None, None


def _normalize_origin(
    origin: str | None,
) -> tuple[str | None, str, str | None]:
    if origin is None or not origin.strip():
        return (
            None,
            "COLLABORATION_NOT_CONFIGURED",
            "未配置在线协作服务地址，请联系部署方",
        )
    text = origin.strip()
    if (
        any(char.isspace() or ord(char) < 33 or char == "\\" for char in text)
        or "?" in text
        or "#" in text
    ):
        return (
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址只能是 HTTPS 源，不能包含路径、查询或凭据",
        )
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return (
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址配置不合法，请联系部署方",
        )
    if parsed.scheme.lower() != "https":
        return (
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址必须使用 HTTPS，请联系部署方",
        )
    if not parsed.hostname:
        return (
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址配置不合法，请联系部署方",
        )
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        return (
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址只能是 HTTPS 源，不能包含路径、查询或凭据",
        )
    if port is not None and not 1 <= port <= 65535:
        return (
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址配置不合法，请联系部署方",
        )
    return f"https://{parsed.netloc}", "COLLABORATION_READY", None


def _packaged_collaboration_origin(
) -> tuple[bool, str | None, str, str | None]:
    """Read the frozen release origin without any network or source fallback.

    Source mode and old frozen builds without the file keep the historical
    ``APP_COLLABORATION_API_ORIGIN`` behavior.  A present but malformed or
    unreadable packaged file is fail-closed rather than silently letting an
    environment value override release metadata.
    """

    if not getattr(sys, "frozen", False):
        return False, None, "", None
    meipass = getattr(sys, "_MEIPASS", None)
    if not isinstance(meipass, str) or not meipass:
        # An old/partial frozen build has no trusted packaged file.
        return False, None, "", None
    try:
        path = Path(meipass) / "collaboration_release.json"
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, None, "", None
    except (OSError, ValueError, TypeError):
        return (
            True,
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址配置读取失败，请联系部署方",
        )
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return (
            True,
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址配置不合法，请联系部署方",
        )
    if (
        not isinstance(payload, dict)
        or set(payload) != {"origin"}
        or not isinstance(payload.get("origin"), str)
    ):
        return (
            True,
            None,
            "COLLABORATION_ORIGIN_INVALID",
            "在线协作服务地址配置不合法，请联系部署方",
        )
    origin, code, message = _normalize_origin(payload["origin"])
    if origin is None:
        return (
            True,
            None,
            code or "COLLABORATION_ORIGIN_INVALID",
            message or "在线协作服务地址配置不合法，请联系部署方",
        )
    return True, origin, "COLLABORATION_READY", None


def create_collaboration_proxy(
    *, remembered_store_factory: Callable[[str], Any] | None = None
) -> CollaborationProxy:
    """Build the process-memory proxy; this performs no network request."""
    packaged, origin, code, message = _packaged_collaboration_origin()
    if packaged:
        if origin is None:
            proxy = CollaborationProxy(None)
            proxy._configuration_code = code
            proxy._configuration_error = (
                message or "在线协作服务地址配置不合法，请联系部署方"
            )
            return proxy
        return CollaborationProxy(
            origin, remembered_store_factory=remembered_store_factory
        )
    return CollaborationProxy(
        os.environ.get("APP_COLLABORATION_API_ORIGIN"),
        remembered_store_factory=remembered_store_factory,
    )


def _proxy(request: Request) -> CollaborationProxy:
    proxy = getattr(request.app.state, "collaboration_proxy", None)
    if proxy is None:
        raise _not_configured()
    return proxy


collaboration_router = APIRouter(
    prefix="/api/local/collaboration",
    tags=["collaboration-proxy"],
)


@collaboration_router.get("/status", response_model=StatusOut)
def collaboration_status(
    proxy: CollaborationProxy = Depends(_proxy),
) -> StatusOut:
    return proxy.status()


@collaboration_router.post("/connect", response_model=StatusOut)
def collaboration_connect(
    request: Request,
    data: ConnectIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> StatusOut:
    status = proxy.connect(
        data.credential,
        data.expected_teacher_id,
        data.expected_school_id,
    )
    _remember_link(request, status)
    return status


def _remember_link(request: Request, status: StatusOut) -> None:
    """Record the non-secret link hint after a successful connect/redeem.

    Only the local profile and the service-side school/teacher ids are stored;
    the bearer stays memory-only.  This is what lets a later reset recognise that
    this archive once used collaboration (and therefore must reconnect rather
    than silently leave server-side data behind).  Best effort: a failure here
    never breaks the connection itself.
    """
    try:
        from app.local import collaboration_hint

        runtime = getattr(request.app.state, "runtime", None)
        teacher = status.teacher
        if runtime is None or teacher is None:
            return
        profile_id = None
        session = runtime.session()
        try:
            from sqlalchemy import select as _select

            from app.local.models import LocalProfile

            row = session.scalars(_select(LocalProfile).limit(1)).first()
            profile_id = str(row.id) if row is not None else None
        finally:
            session.close()
        if not profile_id:
            return
        collaboration_hint.record_hint(
            runtime.db_path,
            profile_id=profile_id,
            school_id=str(teacher.school_id),
            teacher_id=str(teacher.teacher_id),
        )
    except Exception:  # noqa: BLE001 - hint is an aid, never a gate
        pass


@collaboration_router.post("/disconnect", response_model=StatusOut)
def collaboration_disconnect(
    proxy: CollaborationProxy = Depends(_proxy),
) -> StatusOut:
    return proxy.disconnect()


@collaboration_router.post("/redeem", response_model=RedeemResultOut)
def collaboration_redeem(
    request: Request,
    data: RedeemIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> RedeemResultOut:
    result = proxy.redeem(data.code)
    if result.connected and result.teacher is not None:
        _remember_link(
            request,
            StatusOut(
                configured=True,
                connected=True,
                teacher=result.teacher,
                message=None,
            ),
        )
    return result


@collaboration_router.get("/classes", response_model=list[ClassOut])
def collaboration_classes(
    proxy: CollaborationProxy = Depends(_proxy),
) -> list[ClassOut]:
    return proxy.classes()


@collaboration_router.get("/class", response_model=MembershipEnvelope)
def collaboration_membership(
    proxy: CollaborationProxy = Depends(_proxy),
) -> MembershipEnvelope:
    return MembershipEnvelope(membership=proxy.membership())


@collaboration_router.put("/class", response_model=MembershipOut)
def collaboration_select_class(
    data: SelectClassIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> MembershipOut:
    return proxy.select_class(data.class_id)


@collaboration_router.delete("/class", response_model=RemoveClassOut)
def collaboration_leave_class(
    proxy: CollaborationProxy = Depends(_proxy),
) -> RemoveClassOut:
    proxy.leave_class()
    return RemoveClassOut(removed=True)


@collaboration_router.get("/promotion", response_model=PromotionOverview)
def collaboration_promotion(
    proxy: CollaborationProxy = Depends(_proxy),
) -> PromotionOverview:
    return proxy.promotion()


@collaboration_router.post("/promotion", response_model=PromotionResult)
def collaboration_promote(
    data: PromotionIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> PromotionResult:
    return proxy.promote(data)


@collaboration_router.get(
    "/promotion/operations/{request_id}",
    response_model=PromotionResult,
)
def collaboration_promotion_operation(
    request_id: UUID,
    proxy: CollaborationProxy = Depends(_proxy),
) -> PromotionResult:
    return proxy.promotion_operation(request_id)


@collaboration_router.get("/classmates", response_model=list[ClassmateOut])
def collaboration_classmates(
    proxy: CollaborationProxy = Depends(_proxy),
) -> list[ClassmateOut]:
    return proxy.classmates()


@collaboration_router.get(
    "/classes/{class_id}/weekly/{term_id}/{week_start}",
    response_model=WeeklySharedOut,
)
def collaboration_weekly(
    class_id: UUID,
    term_id: UUID,
    week_start: date,
    proxy: CollaborationProxy = Depends(_proxy),
) -> WeeklySharedOut:
    return proxy.weekly(class_id, term_id, week_start)


@collaboration_router.post(
    "/classes/{class_id}/weekly/{term_id}/{week_start}/save",
    response_model=WeeklySaveOut,
)
def collaboration_weekly_save(
    class_id: UUID,
    term_id: UUID,
    week_start: date,
    data: WeeklySaveIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> WeeklySaveOut:
    return proxy.save_weekly(class_id, term_id, week_start, data)


@collaboration_router.post(
    "/classes/{class_id}/weekly/{term_id}/{week_start}/confirm",
    response_model=WeeklyConfirmOut,
)
def collaboration_weekly_confirm(
    class_id: UUID,
    term_id: UUID,
    week_start: date,
    data: WeeklyConfirmIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> WeeklyConfirmOut:
    return proxy.confirm_weekly(class_id, term_id, week_start, data)


@collaboration_router.get(
    "/classes/{class_id}/weekly/{term_id}/{week_start}/confirmations/{confirmation_id}",
    response_model=WeeklyConfirmationOut,
)
def collaboration_weekly_confirmation(
    class_id: UUID,
    term_id: UUID,
    week_start: date,
    confirmation_id: UUID,
    proxy: CollaborationProxy = Depends(_proxy),
) -> WeeklyConfirmationOut:
    return WeeklyConfirmationOut.model_validate(
        proxy.weekly_confirmation(
            class_id, term_id, week_start, confirmation_id
        )
    )


@collaboration_router.get(
    "/classes/{class_id}/weekly/{term_id}/{week_start}/operations/{request_id}",
    response_model=WeeklyOperationOut,
)
def collaboration_weekly_operation(
    class_id: UUID,
    term_id: UUID,
    week_start: date,
    request_id: UUID,
    proxy: CollaborationProxy = Depends(_proxy),
) -> WeeklyOperationOut:
    return proxy.weekly_operation(class_id, term_id, week_start, request_id)


@collaboration_router.get("/game-config", response_model=ConfigCurrentOut)
def collaboration_game_config(
    proxy: CollaborationProxy = Depends(_proxy),
) -> ConfigCurrentOut:
    return proxy.own_config()


@collaboration_router.put("/game-config", response_model=ConfigSaveOut)
def collaboration_save_game_config(
    data: SaveGameConfigIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> ConfigSaveOut:
    return proxy.save_config(data)


@collaboration_router.post(
    "/game-config/preview", response_model=ConfigPreviewOut
)
def collaboration_preview_game_config(
    data: PreviewImportIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> ConfigPreviewOut:
    return proxy.preview_import(data)


@collaboration_router.post(
    "/game-config/confirm", response_model=ConfigConfirmOut
)
def collaboration_confirm_game_config(
    data: ConfirmImportIn,
    proxy: CollaborationProxy = Depends(_proxy),
) -> ConfigConfirmOut:
    return proxy.confirm_import(data)


@collaboration_router.get(
    "/game-config/operations/{request_id}",
    response_model=OperationOut,
)
def collaboration_game_config_operation(
    request_id: UUID,
    proxy: CollaborationProxy = Depends(_proxy),
) -> OperationOut:
    return proxy.operation(request_id)
