from __future__ import annotations

import re
import secrets
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import (
    CSRF_HEADER_NAME,
    MAX_REQUEST_BYTES,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    UPSTREAM_TIMEOUT_SECONDS,
    RuntimeConfig,
    host_header_matches,
    resolve_config,
)
from .errors import ApiError
from .service import GatewayService, WebSession
from .upstream import HttpUpstreamTransport, UpstreamTransport
from .validation import (
    DataError,
    parse_uuid_value,
    parse_week_start,
)

NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}
WRITE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}
_SID_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


class Utf8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"

def _error_response(status_code: int, detail: str) -> Utf8JSONResponse:
    return Utf8JSONResponse(
        {"detail": detail},
        status_code=status_code,
        headers=NO_STORE_HEADERS,
    )


class GuardMiddleware:
    def __init__(self, app: ASGIApp, config: RuntimeConfig) -> None:
        self.app = app
        self.config = config

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = MutableHeaders(scope=message)
                for name, value in NO_STORE_HEADERS.items():
                    headers[name] = value
                if headers.get("content-type") == "application/json":
                    headers["content-type"] = "application/json; charset=utf-8"
            await send(message)

        headers = Headers(scope=scope)
        host_values = headers.getlist("host")
        if len(host_values) != 1 or not host_header_matches(
            host_values[0], self.config
        ):
            response = _error_response(400, "请求地址无效")
            await response(scope, receive, send_with_headers)
            return
        origin_values = headers.getlist("origin")
        method = str(scope.get("method", "GET")).upper()
        if method in WRITE_METHODS:
            if origin_values != [self.config.allowed_origin]:
                response = _error_response(403, "请求来源无效")
                await response(scope, receive, send_with_headers)
                return
        elif origin_values and origin_values != [self.config.allowed_origin]:
            response = _error_response(403, "请求来源无效")
            await response(scope, receive, send_with_headers)
            return
        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            if response_started:
                return
            response = _error_response(500, "服务内部错误")
            await response(scope, receive, send_with_headers)

def _extract_session_id(request: Request) -> str | None:
    values = request.headers.getlist("cookie")
    found: list[str] = []
    for header in values:
        for part in header.split(";"):
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            if name.strip() != SESSION_COOKIE_NAME:
                continue
            value = value.strip()
            if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            found.append(value)
    if len(found) != 1:
        return None
    sid = found[0]
    if not _SID_RE.fullmatch(sid):
        return None
    return sid


def _set_session_cookie(
    response: Response, sid: str, session_ttl_seconds: float
) -> None:
    max_age = max(0, int(session_ttl_seconds))
    response.headers.append(
        "set-cookie",
        f"{SESSION_COOKIE_NAME}={sid}; HttpOnly; Secure; "
        f"SameSite=Strict; Path=/; Max-Age={max_age}",
    )


def _clear_session_cookie(response: Response) -> None:
    response.headers.append(
        "set-cookie",
        f"{SESSION_COOKIE_NAME}=; HttpOnly; Secure; SameSite=Strict; "
        "Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
    )


def _require_csrf(request: Request, record: WebSession) -> None:
    values = request.headers.getlist(CSRF_HEADER_NAME)
    if len(values) != 1:
        raise ApiError(403, "页面会话已变更，请刷新后重试")
    supplied = values[0]
    if not supplied.isascii() or not secrets.compare_digest(
        supplied.encode("ascii"), record.csrf.encode("ascii")
    ):
        raise ApiError(403, "页面会话已变更，请刷新后重试")

def _require_authenticated(
    request: Request, service: GatewayService
) -> tuple[str, WebSession]:
    sid, record = service.require_session(_extract_session_id(request))
    _require_csrf(request, record)
    return sid, record


async def _read_body_bytes(request: Request) -> bytes:
    content_types = request.headers.getlist("content-type")
    if len(content_types) > 1:
        raise ApiError(422, "请求格式无效")
    if content_types:
        media, *params = content_types[0].split(";")
        if media.strip().lower() != "application/json":
            raise ApiError(422, "请求格式无效")
        for param in params:
            if "=" not in param:
                continue
            key, value = param.split("=", 1)
            if (
                key.strip().lower() == "charset"
                and value.strip().strip('"').lower()
                not in ("utf-8", "utf8")
            ):
                raise ApiError(422, "请求格式无效")
    lengths = request.headers.getlist("content-length")
    if len(lengths) > 1:
        raise ApiError(422, "请求内容无效")
    if lengths:
        raw_length = lengths[0].strip()
        if (
            not raw_length.isascii()
            or not raw_length.isdigit()
            or int(raw_length) > MAX_REQUEST_BYTES
        ):
            raise ApiError(422, "请求内容无效")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_REQUEST_BYTES:
            raise ApiError(422, "请求内容无效")
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body:
        raise ApiError(422, "请求内容无效")
    return body


def _path_uuid(value: str) -> str:
    try:
        return parse_uuid_value(value)
    except DataError as exc:
        raise ApiError(422, "请求参数无效") from exc


def _path_week(value: str) -> tuple[date, str]:
    try:
        return parse_week_start(value)
    except DataError as exc:
        raise ApiError(422, "请求参数无效") from exc

def _resolve_static_file(root: Path, relative: str) -> Path | None:
    if not relative:
        return None
    parts = relative.split("/")
    for part in parts:
        if (
            not part
            or part in (".", "..")
            or part.startswith(".")
            or "\\" in part
            or ":" in part
            or "\x00" in part
        ):
            return None
    try:
        root_resolved = root.resolve(strict=True)
    except OSError:
        return None
    if not root_resolved.is_dir():
        return None
    current = root
    for part in parts:
        current = current / part
        try:
            if current.is_symlink():
                return None
        except OSError:
            return None
    try:
        resolved = current.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file():
        return None
    try:
        if not resolved.is_relative_to(root_resolved):
            return None
    except ValueError:
        return None
    return resolved

def create_app(
    *,
    clock: Any = None,
    session_ttl_seconds: float = SESSION_TTL_SECONDS,
    transport: UpstreamTransport | None = None,
    frontend_dir: str | Path | None = None,
    allowed_origin: str | None = None,
    upstream_timeout: float = UPSTREAM_TIMEOUT_SECONDS,
) -> FastAPI:
    if transport is None:
        config = resolve_config(allowed_origin=allowed_origin)
        transport = HttpUpstreamTransport(
            config.upstream_origin, timeout=upstream_timeout
        )
    else:
        config = resolve_config(
            allowed_origin=allowed_origin,
            require_upstream_env=False,
        )
    frontend_root = (
        Path(frontend_dir)
        if frontend_dir is not None
        else Path(__file__).resolve().parents[2] / "frontend" / "dist"
    )
    service = GatewayService(
        transport=transport,
        clock=clock,
        session_ttl_seconds=session_ttl_seconds,
    )
    app = FastAPI(
        title="Kindergarten Manager Web Trial",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        default_response_class=Utf8JSONResponse,
        redirect_slashes=False,
    )
    app.add_middleware(GuardMiddleware, config=config)
    app.state.allowed_origin = config.allowed_origin
    app.state.upstream_origin = config.upstream_origin
    app.state.session_ttl_seconds = session_ttl_seconds
    app.state.frontend_root = frontend_root

    @app.exception_handler(ApiError)
    async def api_error_handler(
        request: Request, exc: ApiError
    ) -> Utf8JSONResponse:
        return _error_response(exc.status_code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> Utf8JSONResponse:
        return _error_response(422, "请求内容无效")

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        request: Request, exc: StarletteHTTPException
    ) -> Utf8JSONResponse:
        details = {404: "接口不存在", 405: "请求方法不允许"}
        detail = details.get(exc.status_code, "请求失败")
        response = Utf8JSONResponse(
            {"detail": detail},
            status_code=exc.status_code,
            headers=dict(exc.headers or {}),
        )
        return response

    @app.exception_handler(Exception)
    async def unhandled_error_handler(
        request: Request, exc: Exception
    ) -> Utf8JSONResponse:
        return _error_response(500, "服务内部错误")

    @app.post("/api/web/session")
    async def create_session(request: Request) -> Response:
        body = await _read_body_bytes(request)
        old_sid = _extract_session_id(request)
        sid, record, payload = await service.login(body, old_sid)
        response = Utf8JSONResponse(payload)
        _set_session_cookie(response, sid, session_ttl_seconds)
        return response

    @app.get("/api/web/session")
    async def read_session(request: Request) -> Response:
        sid, record = service.require_session(_extract_session_id(request))
        payload = await service.session_context(sid, record)
        return Utf8JSONResponse(payload)

    @app.delete("/api/web/session")
    async def delete_session(request: Request) -> Response:
        sid, record = _require_authenticated(request, service)
        service.logout(sid)
        response = Response(status_code=204)
        _clear_session_cookie(response)
        return response

    @app.put("/api/web/me/class")
    async def put_class(request: Request) -> Response:
        sid, record = _require_authenticated(request, service)
        body = await _read_body_bytes(request)
        payload = await service.bind_class(sid, record, body)
        return Utf8JSONResponse(payload)

    week_base = "/api/web/classes/{class_id}/weekly/{term_id}/{week_start}"

    @app.get(week_base)
    async def get_week(
        class_id: str,
        term_id: str,
        week_start: str,
        request: Request,
    ) -> Response:
        sid, record = _require_authenticated(request, service)
        cid = _path_uuid(class_id)
        tid = _path_uuid(term_id)
        week_date, week = _path_week(week_start)
        ctx, week_dates = await service.resolve_week(
            sid, record, cid, tid, week, week_date
        )
        payload = await service.read_week(
            sid, record, ctx, cid, tid, week, week_dates
        )
        return Utf8JSONResponse(payload)

    @app.post(week_base + "/save")
    async def save_week(
        class_id: str,
        term_id: str,
        week_start: str,
        request: Request,
    ) -> Response:
        sid, record = _require_authenticated(request, service)
        cid = _path_uuid(class_id)
        tid = _path_uuid(term_id)
        week_date, week = _path_week(week_start)
        ctx, week_dates = await service.resolve_week(
            sid, record, cid, tid, week, week_date
        )
        body = await _read_body_bytes(request)
        payload = await service.save_week(
            sid, record, ctx, cid, tid, week, week_dates, body
        )
        return Utf8JSONResponse(payload)

    @app.post(week_base + "/confirm")
    async def confirm_week(
        class_id: str,
        term_id: str,
        week_start: str,
        request: Request,
    ) -> Response:
        sid, record = _require_authenticated(request, service)
        cid = _path_uuid(class_id)
        tid = _path_uuid(term_id)
        week_date, week = _path_week(week_start)
        ctx, week_dates = await service.resolve_week(
            sid, record, cid, tid, week, week_date
        )
        body = await _read_body_bytes(request)
        payload = await service.confirm_week(
            sid, record, ctx, cid, tid, week, body
        )
        return Utf8JSONResponse(payload)

    @app.get(week_base + "/confirmations/{confirmation_id}")
    async def read_confirmation(
        class_id: str,
        term_id: str,
        week_start: str,
        confirmation_id: str,
        request: Request,
    ) -> Response:
        sid, record = _require_authenticated(request, service)
        cid = _path_uuid(class_id)
        tid = _path_uuid(term_id)
        week_date, week = _path_week(week_start)
        confirmation = _path_uuid(confirmation_id)
        ctx, week_dates = await service.resolve_week(
            sid, record, cid, tid, week, week_date
        )
        payload = await service.read_confirmation(
            sid, record, ctx, cid, tid, week, confirmation
        )
        return Utf8JSONResponse(payload)

    @app.get(week_base + "/operations/{request_id}")
    async def read_operation(
        class_id: str,
        term_id: str,
        week_start: str,
        request_id: str,
        request: Request,
    ) -> Response:
        sid, record = _require_authenticated(request, service)
        cid = _path_uuid(class_id)
        tid = _path_uuid(term_id)
        week_date, week = _path_week(week_start)
        operation_id = _path_uuid(request_id)
        ctx, week_dates = await service.resolve_week(
            sid, record, cid, tid, week, week_date
        )
        payload = await service.read_operation(
            sid, record, ctx, cid, tid, week, week_dates, operation_id
        )
        return Utf8JSONResponse(payload)

    known_api_path = re.compile(
        r"^/api/web(?:/session|/me/class|/classes/[^/]+/weekly/[^/]+/[^/]+"
        r"(?:/save|/confirm|/confirmations/[^/]+|/operations/[^/]+)?)$"
    )

    @app.api_route(
        "/api/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    )
    async def api_unknown(path: str) -> Response:
        if known_api_path.fullmatch("/api/" + path):
            raise ApiError(405, "请求方法不允许")
        raise ApiError(404, "接口不存在")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"])
    async def serve_static(path: str, request: Request) -> Response:
        if path == "api" or path.startswith("api/"):
            raise ApiError(404, "接口不存在")
        if path == "" or path == "index.html":
            target = _resolve_static_file(frontend_root, "index.html")
            if target is None:
                raise ApiError(404, "页面尚未构建")
        else:
            target = _resolve_static_file(frontend_root, path)
            if target is None:
                raise ApiError(404, "没有找到页面资源")
        return FileResponse(target)

    return app
