from __future__ import annotations

import asyncio
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable

from .config import SESSION_TTL_SECONDS, UPSTREAM_PREFIX
from .errors import ApiError
from .upstream import (
    UpstreamInvalid,
    UpstreamTimeout,
    UpstreamTransport,
    UpstreamUnavailable,
)
from .validation import (
    DataError,
    parse_iso_date,
    parse_strict_json_bytes,
    validate_class_body,
    validate_classes,
    validate_confirm_body,
    validate_confirmation_fields,
    validate_me,
    validate_membership,
    validate_operation_response,
    validate_optional_echo,
    validate_promotion,
    validate_redeem_response,
    validate_save_body,
    validate_session_body,
    validate_week_response,
    week_dates_for,
)


@dataclass(frozen=True)
class WebSession:
    upstream_token: str = field(repr=False)
    csrf: str = field(repr=False)
    expires_at: float


@dataclass(frozen=True)
class VerifiedContext:
    teacher_id: str
    name: str
    school_id: str
    school: str
    class_id: str | None
    class_name: str | None
    classes: list[dict[str, Any]]
    terms: list[dict[str, Any]]

class GatewayService:
    def __init__(
        self,
        *,
        transport: UpstreamTransport,
        clock: Callable[[], float] | None = None,
        session_ttl_seconds: float = SESSION_TTL_SECONDS,
    ) -> None:
        self._transport = transport
        self._clock = clock if clock is not None else time.time
        self._ttl = session_ttl_seconds
        self._lock = threading.RLock()
        self._sessions: dict[str, WebSession] = {}
        self._seen: dict[
            tuple[str, str, str], dict[str, dict[str, Any]]
        ] = {}

    def _purge_expired_locked(self) -> None:
        now = self._clock()
        expired = [
            sid
            for sid, record in self._sessions.items()
            if now >= record.expires_at
        ]
        for sid in expired:
            self._sessions.pop(sid, None)

    def require_session(self, sid: str | None) -> tuple[str, WebSession]:
        if sid is None:
            raise ApiError(401, "会话无效或已过期")
        with self._lock:
            self._purge_expired_locked()
            record = self._sessions.get(sid)
            if record is None:
                raise ApiError(401, "会话无效或已过期")
            return sid, record

    def _create_session(
        self, upstream_token: str, old_sid: str | None
    ) -> tuple[str, WebSession]:
        with self._lock:
            self._purge_expired_locked()
            if old_sid is not None:
                self._sessions.pop(old_sid, None)
            sid = secrets.token_urlsafe(32)
            while sid in self._sessions:
                sid = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(32)
            record = WebSession(
                upstream_token=upstream_token,
                csrf=csrf,
                expires_at=self._clock() + self._ttl,
            )
            self._sessions[sid] = record
            return sid, record

    def logout(self, sid: str) -> None:
        with self._lock:
            self._purge_expired_locked()
            self._sessions.pop(sid, None)

    def _invalidate(self, sid: str, upstream_token: str) -> None:
        with self._lock:
            record = self._sessions.get(sid)
            if record is not None and record.upstream_token == upstream_token:
                self._sessions.pop(sid, None)

    def _ensure_active(self, sid: str, record: WebSession) -> None:
        with self._lock:
            self._purge_expired_locked()
            if self._sessions.get(sid) is not record:
                raise ApiError(401, "会话无效或已过期")

    def _observe_confirmation(
        self, key: tuple[str, str, str], confirmation: dict[str, Any] | None
    ) -> None:
        if confirmation is None:
            return
        raw = {
            "confirmation_id": confirmation["confirmation_id"],
            "confirmation_version": confirmation["confirmation_version"],
            "version": confirmation["version"],
            "confirmed_by": confirmation["confirmed_by"],
            "confirmed_at": confirmation["confirmed_at"],
        }
        with self._lock:
            self._seen.setdefault(key, {})[raw["confirmation_id"]] = raw

    def _summary_body(
        self, raw: dict[str, Any], ctx: VerifiedContext
    ) -> dict[str, Any]:
        confirmed_by = (
            ctx.name
            if raw["confirmed_by"] is not None
            and raw["confirmed_by"] == ctx.teacher_id
            else "搭班老师"
        )
        return {
            "confirmation_id": raw["confirmation_id"],
            "confirmation_version": raw["confirmation_version"],
            "version": raw["version"],
            "confirmed_by": confirmed_by,
            "confirmed_at": raw["confirmed_at"],
        }

    def _confirmations_for(
        self, key: tuple[str, str, str], ctx: VerifiedContext
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = [
                dict(item) for item in self._seen.get(key, {}).values()
            ]
        items.sort(
            key=lambda item: (
                item["confirmation_version"],
                item["confirmed_at"],
                item["confirmation_id"],
            ),
            reverse=True,
        )
        return [self._summary_body(item, ctx) for item in items]

    def _snapshot_body(
        self, confirmation: dict[str, Any], ctx: VerifiedContext
    ) -> dict[str, Any]:
        summary = self._summary_body(confirmation, ctx)
        return {**summary, "content": confirmation["content"]}

    def _week_body(
        self,
        parsed: dict[str, Any],
        ctx: VerifiedContext,
        key: tuple[str, str, str],
    ) -> dict[str, Any]:
        return {
            "class_id": parsed["class_id"],
            "term_id": parsed["term_id"],
            "week_start": parsed["week_start"],
            "class_name": parsed["class_name"],
            "term_name": parsed["term_name"],
            "version": parsed["version"],
            "content": parsed["content"],
            "confirmations": self._confirmations_for(key, ctx),
        }

    def context_payload(
        self, ctx: VerifiedContext, csrf: str
    ) -> dict[str, Any]:
        return {
            "teacher_id": ctx.teacher_id,
            "name": ctx.name,
            "school": ctx.school,
            "class_id": ctx.class_id,
            "class_name": ctx.class_name,
            "classes": ctx.classes,
            "terms": ctx.terms,
            "csrf": csrf,
        }

    def _validated(self, validator: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return validator(*args, **kwargs)
        except DataError as exc:
            raise ApiError(502, "上游服务返回无效数据") from exc

    def _perform_request(
        self,
        method: str,
        path: str,
        bearer: str | None,
        payload: Any,
    ) -> Any:
        try:
            return self._transport.request(
                method, path, bearer=bearer, payload=payload
            )
        except UpstreamTimeout as exc:
            raise ApiError(504, "上游服务响应超时，请稍后重试") from exc
        except TimeoutError as exc:
            raise ApiError(504, "上游服务响应超时，请稍后重试") from exc
        except UpstreamUnavailable as exc:
            raise ApiError(503, "上游服务暂不可用，请稍后重试") from exc
        except OSError as exc:
            raise ApiError(503, "上游服务暂不可用，请稍后重试") from exc
        except UpstreamInvalid as exc:
            raise ApiError(502, "上游服务响应无效") from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        bearer: str | None = None,
        payload: Any = None,
    ) -> tuple[int, Any]:
        response = await asyncio.to_thread(
            self._perform_request, method, path, bearer, payload
        )
        if 300 <= response.status < 400:
            raise ApiError(502, "上游服务响应无效")
        if response.status == 200:
            try:
                data = parse_strict_json_bytes(response.body)
            except DataError as exc:
                raise ApiError(502, "上游服务响应无效") from exc
            return response.status, data
        return response.status, None

    async def _checked(
        self,
        sid: str | None,
        token: str,
        method: str,
        path: str,
        payload: Any = None,
    ) -> Any:
        status, data = await self._request(
            method, path, bearer=token, payload=payload
        )
        if status == 200:
            return data
        if status == 401:
            if sid is not None:
                self._invalidate(sid, token)
            raise ApiError(401, "会话已失效，请重新登录")
        raise self._map_status(status)

    @staticmethod
    def _map_status(status: int) -> ApiError:
        if status in (400, 422):
            return ApiError(422, "请求内容不符合要求")
        if status == 403:
            return ApiError(403, "无权访问或执行该操作")
        if status == 404:
            return ApiError(404, "没有找到对应内容")
        if status == 409:
            return ApiError(409, "操作与当前版本冲突，请刷新后重试")
        if status == 429:
            return ApiError(503, "上游服务繁忙，请稍后重试")
        if status == 503:
            return ApiError(503, "上游服务暂不可用，请稍后重试")
        if status == 504:
            return ApiError(504, "上游服务响应超时，请稍后重试")
        if 500 <= status < 600:
            return ApiError(502, "上游服务异常，请稍后重试")
        return ApiError(502, "上游服务响应无效")

    def _redeem_error(self, status: int) -> ApiError:
        if 400 <= status < 500:
            if status in (400, 422):
                return ApiError(422, "加入码或恢复码无效")
            return ApiError(401, "加入码或恢复码无效或已过期")
        return self._map_status(status)

    async def fetch_context(
        self, sid: str | None, token: str
    ) -> VerifiedContext:
        me_raw = await self._checked(sid, token, "GET", UPSTREAM_PREFIX + "/me")
        me = self._validated(validate_me, me_raw)
        classes_raw = await self._checked(
            sid, token, "GET", UPSTREAM_PREFIX + "/classes"
        )
        classes = self._validated(validate_classes, classes_raw)
        membership_raw = await self._checked(
            sid, token, "GET", UPSTREAM_PREFIX + "/me/class"
        )
        membership = self._validated(
            validate_membership,
            membership_raw,
            teacher_id=me["teacher_id"],
            school_id=me["school_id"],
        )
        terms: list[dict[str, Any]] = []
        if membership is not None:
            if membership["class_id"] not in {
                item["class_id"] for item in classes
            }:
                raise ApiError(502, "上游服务返回无效数据")
            promotion_raw = await self._checked(
                sid, token, "GET", UPSTREAM_PREFIX + "/me/class/promotion"
            )
            terms = self._validated(
                validate_promotion,
                promotion_raw,
                class_id=membership["class_id"],
            )
        return VerifiedContext(
            teacher_id=me["teacher_id"],
            name=me["display_name"],
            school_id=me["school_id"],
            school=me["school_name"],
            class_id=(
                membership["class_id"] if membership is not None else None
            ),
            class_name=(
                membership["class_name"] if membership is not None else None
            ),
            classes=classes,
            terms=terms,
        )

    async def login(
        self, raw_body: bytes, old_sid: str | None
    ) -> tuple[str, WebSession, dict[str, Any]]:
        try:
            code = validate_session_body(parse_strict_json_bytes(raw_body))
        except DataError as exc:
            raise ApiError(422, "请求内容无效") from exc
        status, data = await self._request(
            "POST",
            UPSTREAM_PREFIX + "/redeem",
            payload={"code": code},
        )
        if status != 200:
            raise self._redeem_error(status)
        token = self._validated(validate_redeem_response, data)
        ctx = await self.fetch_context(None, token)
        sid, record = self._create_session(token, old_sid)
        self._ensure_active(sid, record)
        return sid, record, self.context_payload(ctx, record.csrf)

    async def session_context(
        self, sid: str, record: WebSession
    ) -> dict[str, Any]:
        ctx = await self.fetch_context(sid, record.upstream_token)
        self._ensure_active(sid, record)
        return self.context_payload(ctx, record.csrf)

    async def bind_class(
        self, sid: str, record: WebSession, raw_body: bytes
    ) -> dict[str, Any]:
        ctx = await self.fetch_context(sid, record.upstream_token)
        self._ensure_active(sid, record)
        if ctx.class_id is not None:
            raise ApiError(409, "已绑定班级，不能更换")
        try:
            target = validate_class_body(parse_strict_json_bytes(raw_body))
        except DataError as exc:
            raise ApiError(422, "请求内容无效") from exc
        if target not in {item["class_id"] for item in ctx.classes}:
            raise ApiError(403, "无权选择该班级")
        self._ensure_active(sid, record)
        raw = await self._checked(
            sid,
            record.upstream_token,
            "PUT",
            UPSTREAM_PREFIX + "/me/class",
            {"class_id": target},
        )
        membership = self._validated(
            validate_membership,
            raw,
            teacher_id=ctx.teacher_id,
            school_id=ctx.school_id,
        )
        if membership is None or membership["class_id"] != target:
            raise ApiError(502, "上游服务返回无效数据")
        new_ctx = await self.fetch_context(sid, record.upstream_token)
        self._ensure_active(sid, record)
        if new_ctx.class_id != target:
            raise ApiError(502, "上游服务返回无效数据")
        return self.context_payload(new_ctx, record.csrf)

    @staticmethod
    def week_path(
        class_id: str, term_id: str, week_start: str
    ) -> str:
        return (
            f"{UPSTREAM_PREFIX}/classes/{class_id}/weekly/"
            f"{term_id}/{week_start}"
        )

    async def resolve_week(
        self,
        sid: str,
        record: WebSession,
        class_id: str,
        term_id: str,
        week_start: str,
        week_date: date,
    ) -> tuple[VerifiedContext, list[str]]:
        ctx = await self.fetch_context(sid, record.upstream_token)
        self._ensure_active(sid, record)
        if ctx.class_id is None or ctx.class_id != class_id:
            raise ApiError(403, "无权访问该班级共享周计划")
        term = next(
            (item for item in ctx.terms if item["term_id"] == term_id),
            None,
        )
        if term is None:
            raise ApiError(422, "所选学期无效")
        start_date = parse_iso_date(term["start_date"])
        end_date = parse_iso_date(term["end_date"])
        if (
            week_date < start_date
            or week_date + timedelta(days=4) > end_date
        ):
            raise ApiError(422, "所选周不在学期范围内")
        return ctx, week_dates_for(week_date)

    def _parse_week(
        self,
        raw: Any,
        class_id: str,
        term_id: str,
        week_start: str,
        week_dates: list[str],
    ) -> dict[str, Any]:
        return self._validated(
            validate_week_response,
            raw,
            class_id=class_id,
            term_id=term_id,
            week_start=week_start,
            week_dates=week_dates,
        )

    async def read_week(
        self,
        sid: str,
        record: WebSession,
        ctx: VerifiedContext,
        class_id: str,
        term_id: str,
        week_start: str,
        week_dates: list[str],
    ) -> dict[str, Any]:
        key = (class_id, term_id, week_start)
        raw = await self._checked(
            sid,
            record.upstream_token,
            "GET",
            self.week_path(class_id, term_id, week_start),
        )
        parsed = self._parse_week(
            raw, class_id, term_id, week_start, week_dates
        )
        self._observe_confirmation(key, parsed["confirmation"])
        body = self._week_body(parsed, ctx, key)
        self._ensure_active(sid, record)
        return body

    async def save_week(
        self,
        sid: str,
        record: WebSession,
        ctx: VerifiedContext,
        class_id: str,
        term_id: str,
        week_start: str,
        week_dates: list[str],
        raw_body: bytes,
    ) -> dict[str, Any]:
        key = (class_id, term_id, week_start)
        try:
            request_id, expected_version, content = validate_save_body(
                parse_strict_json_bytes(raw_body), week_dates
            )
        except DataError as exc:
            raise ApiError(422, "请求内容无效") from exc
        payload = {
            "request_id": request_id,
            "expected_version": expected_version,
            "content": content,
        }
        self._ensure_active(sid, record)
        raw = await self._checked(
            sid,
            record.upstream_token,
            "POST",
            self.week_path(class_id, term_id, week_start) + "/save",
            payload,
        )
        parsed = self._parse_week(
            raw, class_id, term_id, week_start, week_dates
        )
        self._validated(validate_optional_echo, raw, request_id)
        self._observe_confirmation(key, parsed["confirmation"])
        body = self._week_body(parsed, ctx, key)
        self._ensure_active(sid, record)
        return body

    async def confirm_week(
        self,
        sid: str,
        record: WebSession,
        ctx: VerifiedContext,
        class_id: str,
        term_id: str,
        week_start: str,
        raw_body: bytes,
    ) -> dict[str, Any]:
        key = (class_id, term_id, week_start)
        try:
            request_id, expected_version = validate_confirm_body(
                parse_strict_json_bytes(raw_body)
            )
        except DataError as exc:
            raise ApiError(422, "请求内容无效") from exc
        if expected_version == 0:
            raise ApiError(409, "请先保存后再确认")
        self._ensure_active(sid, record)
        raw = await self._checked(
            sid,
            record.upstream_token,
            "POST",
            self.week_path(class_id, term_id, week_start) + "/confirm",
            {
                "request_id": request_id,
                "expected_version": expected_version,
            },
        )
        confirmation = self._validated(
            validate_confirmation_fields,
            raw,
            class_id=class_id,
            term_id=term_id,
            week_start=week_start,
        )
        self._validated(validate_optional_echo, raw, request_id)
        self._observe_confirmation(key, confirmation)
        snapshot = self._snapshot_body(confirmation, ctx)
        self._ensure_active(sid, record)
        return snapshot

    async def read_confirmation(
        self,
        sid: str,
        record: WebSession,
        ctx: VerifiedContext,
        class_id: str,
        term_id: str,
        week_start: str,
        confirmation_id: str,
    ) -> dict[str, Any]:
        key = (class_id, term_id, week_start)
        raw = await self._checked(
            sid,
            record.upstream_token,
            "GET",
            self.week_path(class_id, term_id, week_start)
            + f"/confirmations/{confirmation_id}",
        )
        confirmation = self._validated(
            validate_confirmation_fields,
            raw,
            class_id=class_id,
            term_id=term_id,
            week_start=week_start,
        )
        self._observe_confirmation(key, confirmation)
        snapshot = self._snapshot_body(confirmation, ctx)
        self._ensure_active(sid, record)
        return snapshot

    async def read_operation(
        self,
        sid: str,
        record: WebSession,
        ctx: VerifiedContext,
        class_id: str,
        term_id: str,
        week_start: str,
        week_dates: list[str],
        request_id: str,
    ) -> dict[str, Any]:
        key = (class_id, term_id, week_start)
        raw = await self._checked(
            sid,
            record.upstream_token,
            "GET",
            self.week_path(class_id, term_id, week_start)
            + f"/operations/{request_id}",
        )
        parsed = self._validated(
            validate_operation_response,
            raw,
            class_id=class_id,
            term_id=term_id,
            week_start=week_start,
            week_dates=week_dates,
            request_id=request_id,
        )
        confirmation = parsed["confirmation"]
        self._observe_confirmation(key, confirmation)
        if parsed["kind"] == "save":
            result = self._week_body(parsed["week"], ctx, key)
        else:
            result = self._snapshot_body(confirmation, ctx)
        self._ensure_active(sid, record)
        return {"kind": parsed["kind"], "result": result}
