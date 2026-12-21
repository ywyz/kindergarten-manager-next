from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .schemas import ConfirmIn, SaveIn, SessionIn
from .state import (
    ALLOWED_ORIGIN,
    CLASS_ID,
    SCHOOL_NAME,
    SESSION_TTL_SECONDS,
    TERM_ID,
    WEEK_START,
    Identity,
    ServiceError,
    ServiceState,
)

NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}


class Utf8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


@dataclass(frozen=True)
class AuthContext:
    token: str
    identity: Identity


class OriginAndHeaderMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        origins = Headers(scope=scope).getlist("origin")
        if origins and origins != [ALLOWED_ORIGIN]:
            response = Utf8JSONResponse(
                {"detail": "拒绝异源请求"},
                status_code=403,
                headers=NO_STORE_HEADERS,
            )
            await response(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in NO_STORE_HEADERS.items():
                    headers[name] = value
                content_type = headers.get("content-type")
                if content_type == "application/json":
                    headers["content-type"] = "application/json; charset=utf-8"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _extract_bearer(request: Request) -> str:
    values = request.headers.getlist("authorization")
    if len(values) != 1:
        raise ServiceError(401, "需要有效的会话令牌")
    value = values[0]
    parts = value.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise ServiceError(401, "需要有效的会话令牌")
    return parts[1]


def create_app(
    *,
    clock: Callable[[], float] | None = None,
    session_ttl_seconds: float | None = None,
) -> FastAPI:
    state = ServiceState(
        clock=clock,
        session_ttl_seconds=(
            SESSION_TTL_SECONDS
            if session_ttl_seconds is None
            else session_ttl_seconds
        ),
    )

    app = FastAPI(
        title="Kindergarten Manager P1 Web Simulation",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        default_response_class=Utf8JSONResponse,
        redirect_slashes=False,
    )
    app.add_middleware(OriginAndHeaderMiddleware)

    @app.exception_handler(ServiceError)
    async def service_error_handler(
        request: Request, exc: ServiceError
    ) -> Utf8JSONResponse:
        headers = (
            {"WWW-Authenticate": "Bearer"}
            if exc.status_code == 401
            else None
        )
        return Utf8JSONResponse(
            {"detail": exc.detail},
            status_code=exc.status_code,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> Utf8JSONResponse:
        errors = [
            {
                "type": error.get("type", "value_error"),
                "loc": list(error.get("loc", ())),
                "msg": str(error.get("msg", "")),
            }
            for error in exc.errors()
        ]
        return Utf8JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        request: Request, exc: StarletteHTTPException
    ) -> Utf8JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return Utf8JSONResponse(
            {"detail": detail},
            status_code=exc.status_code,
            headers=dict(exc.headers or {}),
        )

    async def require_auth(request: Request) -> AuthContext:
        token = _extract_bearer(request)
        identity = state.authenticate(token)
        return AuthContext(token=token, identity=identity)

    async def require_week_access(
        class_id: str,
        term_id: str,
        week_start: str,
        auth: AuthContext = Depends(require_auth),
    ) -> AuthContext:
        if (class_id, term_id, week_start) != (
            CLASS_ID,
            TERM_ID,
            WEEK_START,
        ):
            raise ServiceError(404, "没有找到该共享周计划")
        if (
            auth.identity.school != SCHOOL_NAME
            or auth.identity.class_id != CLASS_ID
        ):
            raise ServiceError(403, "无权访问该班级共享周计划")
        return auth

    @app.post("/api/web/session")
    async def create_session(data: SessionIn) -> dict[str, Any]:
        return state.create_session(data.teacher)

    @app.delete("/api/web/session")
    async def delete_session(
        auth: AuthContext = Depends(require_auth),
    ) -> Response:
        state.end_session(auth.token)
        return Response(status_code=204)

    week_path = "/api/web/classes/{class_id}/weekly/{term_id}/{week_start}"

    @app.get(week_path)
    async def read_week(
        auth: AuthContext = Depends(require_week_access),
    ) -> dict[str, Any]:
        return state.read_week(auth.token)

    @app.post(week_path + "/save")
    async def save_week(
        data: SaveIn,
        auth: AuthContext = Depends(require_week_access),
    ) -> dict[str, Any]:
        return state.save(
            auth.token,
            data.request_id,
            data.expected_version,
            data.content.model_dump(mode="json"),
        )

    @app.post(week_path + "/confirm")
    async def confirm_week(
        data: ConfirmIn,
        auth: AuthContext = Depends(require_week_access),
    ) -> dict[str, Any]:
        return state.confirm(
            auth.token,
            data.request_id,
            data.expected_version,
        )

    @app.get(week_path + "/confirmations/{confirmation_id}")
    async def read_confirmation(
        confirmation_id: str,
        auth: AuthContext = Depends(require_week_access),
    ) -> dict[str, Any]:
        return state.read_confirmation(auth.token, confirmation_id)

    @app.get(week_path + "/operations/{request_id}")
    async def read_operation(
        request_id: str,
        auth: AuthContext = Depends(require_week_access),
    ) -> dict[str, Any]:
        return state.read_operation(auth.token, request_id)

    return app
