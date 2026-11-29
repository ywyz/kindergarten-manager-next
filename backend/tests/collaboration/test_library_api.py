"""HTTP route tests for the school activity library collaboration endpoints.

The real router is mounted into a FastAPI app with an in-memory SQLite session
override, so the test proves the actual paths, the bearer dependency and the
response envelopes rather than only calling the service functions.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from app.collaboration.class_promotion_models import (
    ClassPromotionHistory,
    ClassPromotionState,
    CollaborationTerm,
)
from app.collaboration.errors import CollaborationError
from app.collaboration.library_api import admin_router, router
from app.collaboration.library_models import (
    LibraryActivity,
    LibraryActivitySection,
    LibraryActivityVersion,
)
from app.collaboration.models import (
    Classroom,
    School,
    Teacher,
    TeacherClassMembership,
)
from app.collaboration.security import (
    TeacherPrincipal,
    authenticate,
    digest_bearer_token,
)
from app.collaboration.models import TeacherToken
from tests.local.test_library_collaboration_proxy import _request

PEPPER = "synthetic-library-route-pepper-0123456789"


def _section_payload() -> list[dict]:
    return [
        {
            "section_code": "group_activity",
            "content": {"theme": "秋天的树叶", "preparation": "放大镜"},
        }
    ]


def _body(**overrides) -> dict:
    payload = {
        "title": "秋天的树叶",
        "age_band": "middle",
        "summary": "观察落叶",
        "tags": ["秋天"],
        "teaching_tip": "提前收集",
        "sections": _section_payload(),
    }
    payload.update(overrides)
    return payload


class LibraryRouteTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "connect")
        def _register_char_length(dbapi_connection, _record):
            dbapi_connection.create_function("char_length", 1, len)

        with self.engine.begin() as connection:
            for table in (
                School.__table__,
                Classroom.__table__,
                Teacher.__table__,
                TeacherToken.__table__,
                TeacherClassMembership.__table__,
                CollaborationTerm.__table__,
                ClassPromotionState.__table__,
                ClassPromotionHistory.__table__,
                LibraryActivity.__table__,
                LibraryActivityVersion.__table__,
                LibraryActivitySection.__table__,
            ):
                ddl = str(CreateTable(table).compile(dialect=self.engine.dialect))
                ddl = ddl.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
                connection.exec_driver_sql(ddl)
        self.Session = sessionmaker(
            bind=self.engine, autoflush=False, expire_on_commit=False
        )
        self.school_id = uuid4()
        self.other_school_id = uuid4()
        self.teacher_id = uuid4()
        self.foreign_teacher_id = uuid4()
        self.token = "synthetic-bearer-" + uuid4().hex
        now = datetime.now(timezone.utc)
        with self.Session() as session:
            with session.begin():
                session.add_all(
                    [
                        School(id=self.school_id, name="合成幼儿园"),
                        School(id=self.other_school_id, name="外园"),
                    ]
                )
                session.flush()
                session.add_all(
                    [
                        Teacher(
                            id=self.teacher_id,
                            school_id=self.school_id,
                            display_name="合成教师甲",
                            active=True,
                        ),
                        Teacher(
                            id=self.foreign_teacher_id,
                            school_id=self.other_school_id,
                            display_name="外园教师",
                            active=True,
                        ),
                    ]
                )
                session.flush()
                session.add(
                    TeacherToken(
                        id=uuid4(),
                        teacher_id=self.teacher_id,
                        token_hash=digest_bearer_token(self.token, PEPPER),
                    )
                )
        self.app = self._app()

    def _app(self) -> FastAPI:
        from fastapi.responses import JSONResponse

        app = FastAPI()
        app.state.session_factory = self.Session
        app.state.collab_settings = type(
            "Settings",
            (),
            {
                "token_pepper": PEPPER,
                "preview_secret": "synthetic-preview",
                "preview_ttl_seconds": 600,
                "validate": lambda self: None,
            },
        )()
        app.include_router(router)

        @app.exception_handler(CollaborationError)
        async def _collab(_request, exc: CollaborationError):
            return JSONResponse(
                status_code=exc.status_code,
                content={
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        **({"details": exc.details} if exc.details else {}),
                    }
                },
            )

        return app

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def _principal(self) -> TeacherPrincipal:
        with self.Session() as session:
            return authenticate(session, self.token, PEPPER)

    def _publish(self) -> dict:
        status, body = _request_with_headers(
            self.app,
            "POST",
            "/api/collaboration/library/activities",
            _body(),
            self._auth(),
        )
        self.assertEqual(status, 200, body)
        return body

    def test_bearer_is_required(self):
        status, body = _request(
            self.app, "GET", "/api/collaboration/library/activities"
        )
        self.assertEqual(status, 401, body)
        self.assertEqual(body["error"]["code"], "AUTH_REQUIRED")

    def test_publish_list_and_detail_over_http(self):
        published = self._publish()
        self.assertEqual(published["author_teacher_id"], str(self.teacher_id))
        status, listed = _request_with_headers(
            self.app,
            "GET",
            "/api/collaboration/library/activities?q=%E6%94%BE%E5%A4%A7%E9%95%9C",
            None,
            self._auth(),
        )
        self.assertEqual(status, 200, listed)
        self.assertEqual(listed["total"], 1)
        status, opened = _request_with_headers(
            self.app,
            "GET",
            f"/api/collaboration/library/activities/{published['id']}",
            None,
            self._auth(),
        )
        self.assertEqual(status, 200, opened)
        self.assertEqual(opened["sections"][0]["section_title"], "集体活动")

    def test_foreign_teacher_gets_not_found_over_http(self):
        published = self._publish()
        # A token for the other school's teacher.
        with self.Session() as session:
            with session.begin():
                session.add(
                    TeacherToken(
                        id=uuid4(),
                        teacher_id=self.foreign_teacher_id,
                        token_hash=digest_bearer_token("foreign-token", PEPPER),
                    )
                )
        status, body = _request_with_headers(
            self.app,
            "GET",
            f"/api/collaboration/library/activities/{published['id']}",
            None,
            {"Authorization": "Bearer foreign-token"},
        )
        self.assertEqual(status, 404, body)
        self.assertEqual(body["error"]["code"], "LIBRARY_ACTIVITY_NOT_FOUND")

    def test_stale_update_is_409_with_current_version(self):
        published = self._publish()
        status, first = _request_with_headers(
            self.app,
            "PUT",
            f"/api/collaboration/library/activities/{published['id']}",
            {**_body(), "expected_version_no": 1},
            self._auth(),
        )
        self.assertEqual(status, 200, first)
        self.assertEqual(first["version_no"], 2)
        status, stale = _request_with_headers(
            self.app,
            "PUT",
            f"/api/collaboration/library/activities/{published['id']}",
            {**_body(), "expected_version_no": 1},
            self._auth(),
        )
        self.assertEqual(status, 409, stale)
        self.assertEqual(stale["error"]["code"], "LIBRARY_VERSION_CONFLICT")
        self.assertEqual(
            stale["error"]["details"]["current_version_no"], 2
        )

    def test_withdraw_and_list_excludes_it(self):
        published = self._publish()
        status, body = _request_with_headers(
            self.app,
            "POST",
            f"/api/collaboration/library/activities/{published['id']}/withdraw",
            None,
            self._auth(),
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "withdrawn")
        status, listed = _request_with_headers(
            self.app,
            "GET",
            "/api/collaboration/library/activities",
            None,
            self._auth(),
        )
        self.assertEqual(status, 200, listed)
        self.assertEqual(listed["total"], 0)

    def test_admin_withdrawal_route_requires_admin_session(self):
        from app.collaboration.admin_api import get_admin_csrf_principal

        published = self._publish()
        admin_app = FastAPI()
        admin_app.state.session_factory = self.Session
        admin_app.state.collab_settings = self.app.state.collab_settings
        admin_app.include_router(admin_router)

        @admin_app.exception_handler(CollaborationError)
        async def _collab(_request, exc: CollaborationError):
            from fastapi.responses import JSONResponse

            return JSONResponse(
                status_code=exc.status_code,
                content={"error": {"code": exc.code, "message": exc.message}},
            )

        # Without the admin cookie dependency override the real admin check
        # refuses the call; the route must not be reachable by a teacher token.
        status, body = _request_with_headers(
            admin_app,
            "POST",
            f"/api/collaboration/admin/schools/{self.school_id}"
            f"/library/activities/{published['id']}/withdraw",
            None,
            self._auth(),
        )
        self.assertIn(status, (401, 403), body)

        # With a valid admin principal override the withdrawal succeeds only
        # for the school named in the path.
        from app.collaboration.admin_service import AdminPrincipal

        admin_app.dependency_overrides[get_admin_csrf_principal] = lambda: (
            AdminPrincipal(
                admin_id=uuid4(),
                username="synthetic-admin",
                session_id=uuid4(),
                csrf_hash="C" * 64,
            )
        )
        status, body = _request_with_headers(
            admin_app,
            "POST",
            f"/api/collaboration/admin/schools/{self.other_school_id}"
            f"/library/activities/{published['id']}/withdraw",
            None,
            {},
        )
        self.assertEqual(status, 404, body)
        self.assertEqual(body["error"]["code"], "LIBRARY_ACTIVITY_NOT_FOUND")
        status, body = _request_with_headers(
            admin_app,
            "POST",
            f"/api/collaboration/admin/schools/{self.school_id}"
            f"/library/activities/{published['id']}/withdraw",
            None,
            {},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "withdrawn")

    def test_invalid_body_is_422(self):
        status, body = _request_with_headers(
            self.app,
            "POST",
            "/api/collaboration/library/activities",
            {"title": "", "age_band": "middle", "sections": []},
            self._auth(),
        )
        self.assertEqual(status, 422, body)


class _Headers(dict):
    pass


def _request_with_headers(app, method, path, body=None, headers=None):
    """Drive the ASGI app with extra headers (no httpx in this venv)."""
    import asyncio
    import json

    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    sent = False
    status = None
    chunks: list[bytes] = []
    extra = [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path.split("?")[0],
        "raw_path": path.split("?")[0].encode("utf-8"),
        "query_string": path.split("?")[1].encode("utf-8") if "?" in path else b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(raw)).encode()),
            *extra,
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    payload = json.loads(b"".join(chunks).decode("utf-8")) if chunks else None
    return status, payload


if __name__ == "__main__":
    unittest.main()
