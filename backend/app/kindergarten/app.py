from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..p3_close.anchor import AnchorError
from . import identity, offline, permissions, plan_records
from .db import check_engine, run
from .security import (authenticate, consume_challenge, digest, issue_challenge,
                       login, new_device_key, require, verify_fields)
from .service import read_version, recovery, save_version


def create_app(*, engine, master_key: bytes, origin: str, isolated=False,
               ttl_ms=1800000, verify_interval_ms=None, personal_enabled=False,
               protection=None):
    url = urlsplit(origin)
    if verify_interval_ms is None:
        verify_interval_ms = ttl_ms
    if (isolated is not True or url.hostname != "127.0.0.1" or not url.port
            or origin != f"{url.scheme}://127.0.0.1:{url.port}"
            or url.scheme not in ("http", "https") or not isinstance(master_key, bytes)
            or len(master_key) != 32 or not 0 < ttl_ms <= 86400000
            or type(verify_interval_ms) is not int or not 0 < verify_interval_ms
            or type(personal_enabled) is not bool
            or (protection is not None
                and not callable(getattr(protection, "verify_garden", None)))):
        raise ValueError("explicit isolated loopback settings required")
    check_engine(engine)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    cookie = dict(secure=url.scheme == "https", httponly=True, samesite="strict", path="/api/web")

    def _runtime_verify():
        """Run the real garden protection check off the ASGI event loop.

        The pooled connection is closed and returned inside this worker
        thread before it returns; failures map to sanitized codes."""
        try:
            with engine.connect() as conn:
                protection.verify_garden(conn)
            return None
        except AnchorError as exc:
            return exc.status_code, exc.code
        except Exception:
            return 503, "GARDEN_PROTECTION_UNAVAILABLE"

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if (request.headers.get("host") != url.netloc
                or request.headers.get("origin", origin) != origin
                or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
                or (request.method == "POST" and request.headers.get("origin") != origin)):
            return Response(status_code=403)
        if protection is not None:
            failed = await run_in_threadpool(_runtime_verify)
            if failed is not None:
                status_code, code = failed
                return JSONResponse(
                    {"boundary": "kindergarten", "error": {"code": code}},
                    status_code=status_code,
                    headers={"Cache-Control": "no-store"})
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(HTTPException)
    async def error(request, exc):
        return JSONResponse({"boundary": "kindergarten", "error": {"code": exc.detail}},
                            status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"error": {"code": "INVALID_INPUT"}}, status_code=422)

    def verify_protection(conn):
        if protection is not None:
            # Runtime protection facts are reloaded from the private
            # manifest path and the storage layer on every request.
            try:
                protection.verify_garden(conn)
            except AnchorError as exc:
                raise HTTPException(exc.status_code, exc.code)

    def check(conn, request, pinned=True):
        auth = authenticate(conn, request.cookies.get("kg_session", ""),
                            request.cookies.get("kg_device", ""),
                            request.headers.get("x-kg-page", "") if pinned else None,
                            class_of=identity.member_lookup(conn))
        verify_protection(conn)
        return identity.attach_account(auth, conn)

    @app.post("/api/web/device/new")
    def new_key():
        return new_device_key(master_key, origin)

    @app.post("/api/web/device/challenge")
    def challenge(request: Request, data: dict):
        with engine.begin() as conn:
            guard = ""
            if data.get("action") != "login":
                auth = check(conn, request)
                require(auth["device_key_id"] and auth["device_key_id"] == data.get("key_id")
                        and auth["identity"]["teacher"] == data.get("teacher"))
                guard = auth["guard"]
            return issue_challenge(conn, origin, data, guard)

    @app.post("/api/web/login")
    def sign_in(request: Request, response: Response, data: dict):
        teacher, password, pairing = (data.get(k, "") for k in ("teacher", "password", "pairing"))
        require(all(isinstance(x, str) and len(x) <= 256 for x in (teacher, password, pairing))
                and teacher and password, 422, "INVALID_INPUT")
        key_id = None
        if protection is not None:
            with engine.connect() as probe:
                verify_protection(probe)
        if "device_signature" in data:
            key_id = consume_challenge(engine, master_key, origin, data["device_signature"],
                                       "login", teacher, pairing)
        with engine.begin() as conn:
            verify_protection(conn)
            person = identity.resolve_account(conn, teacher, password)
            if person is None:
                identity.require_not_reserved(conn, teacher)
                target, class_of = teacher, None
            else:
                target, class_of = person, identity.member_lookup(conn)
            token, proof = login(conn, target, password, request.cookies.get("kg_device", ""),
                                 pairing, ttl_ms, key_id=key_id, class_of=class_of)
            result = identity.attach_account(
                authenticate(conn, token, proof, class_of=class_of), conn)
            result.update(verify_fields(result["expires_at"], verify_interval_ms))
            if personal_enabled and plan_records.personal_ready(conn, result):
                result["personal_schema"] = 1
        response.set_cookie("kg_session", token, **cookie)
        response.set_cookie("kg_device", proof, max_age=None if key_id else 31536000, **cookie)
        return result

    @app.get("/api/web/session")
    def session(request: Request):
        with engine.begin() as conn:
            result = identity.attach_account(
                check(conn, request, pinned=False), conn)
            result.update(verify_fields(result["expires_at"], verify_interval_ms))
            if personal_enabled and plan_records.personal_ready(conn, result):
                result["personal_schema"] = 1
            return result

    @app.post("/api/web/logout")
    def logout(request: Request, data: dict | None = None):
        with engine.begin() as conn:
            auth = check(conn, request)
            token_hash = digest(request.cookies["kg_session"])
            receipt, revoke = None, True
            # No body and {} keep the frozen response {"revoked": True}.
            if data is not None and data != {}:
                receipt, revoke = permissions.logout_receipt(
                    conn, auth, data, token_hash)
            if revoke:
                run(conn, "UPDATE kg_session SET revoked=1 WHERE token_hash=:h",
                    h=token_hash)
        # A delayed Set-Cookie deletion could destroy a newer login.
        result = {"revoked": True}
        if receipt is not None:
            result["receipt"] = receipt
        return result

    @app.post("/api/web/recovery/{action}")
    def authorize(request: Request, action: str, data: dict):
        key_id = None
        if "device_signature" in data:
            key_id = consume_challenge(engine, master_key, origin, data["device_signature"],
                                       action, data.get("teacher"),
                                       guard=request.headers.get("x-kg-page", ""))
        with engine.begin() as conn:
            auth = check(conn, request)
            require(auth["device_key_id"] == key_id)
            if key_id:
                require(auth["identity"]["teacher"] == data.get("teacher"))
            return recovery(conn, auth, master_key, action, data)

    @app.post("/api/web/daily-plans/versions")
    def save(request: Request, data: dict):
        with engine.begin() as conn:
            auth = check(conn, request)
            if protection is not None and not personal_enabled:
                raise HTTPException(409, "PERSONAL_NOT_READY")
            return save_version(conn, auth, data, personal=personal_enabled)

    @app.get("/api/web/pending-operations/{op}")
    def lookup(request: Request, op: str):
        with engine.begin() as conn:
            return read_version(conn, check(conn, request), op=op)

    @app.get("/api/web/daily-plans/{plan}/versions/{version}")
    def version_at(request: Request, plan: str, version: int):
        with engine.begin() as conn:
            return read_version(conn, check(conn, request), version=version, plan=plan)

    identity.register_routes(app, engine, origin, ttl_ms,
                             mappings=None if protection is None else protection.mappings)
    offline.register_routes(app, engine, origin)
    permissions.register_routes(app, engine, origin)
    if personal_enabled:
        plan_records.register_routes(app, engine, origin,
                                     protection=protection)

    return app
