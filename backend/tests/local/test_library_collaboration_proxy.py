"""Local school-activity-library relay tests (no DB, no network).

Covers the fixed endpoint allowlist, sanitized response validation, the request
body contract (whitelisted fields only, no local identities) and that the real
routes are mounted on the local collaboration router rather than existing as
dangling handlers.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from uuid import UUID, uuid4

from fastapi import FastAPI
from pydantic import ValidationError

from app.local.collaboration_proxy import (
    CollaborationProxy,
    _endpoint_allowed,
)
from app.local.library_proxy import (
    LibraryActivityDetail,
    LibraryActivityList,
    LibraryAutoShareIn,
    LibraryPublishIn,
    LibrarySectionIn,
    LibraryUpdateIn,
    LibraryWithdrawOut,
    library_endpoint_allowed,
    library_router,
)

ACTIVITY_ID = UUID("11111111-2222-3333-4444-555555555555")


def _request(app: FastAPI, method: str, path: str, body: dict | None = None):
    """Drive the ASGI app without httpx (not installed in this venv)."""
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    sent = False
    status = None
    headers: list[tuple[bytes, bytes]] = []
    chunks: list[bytes] = []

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
        nonlocal status, headers
        if message["type"] == "http.response.start":
            status = message["status"]
            headers = message.get("headers", [])
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    payload = json.loads(b"".join(chunks).decode("utf-8")) if chunks else None
    return status, payload


def group() -> dict:
    return {
        "group_kind": "collective",
        "games": [{"name": "建构游戏"}],
        "focus_guidance": "关注合作",
        "shared_objectives": "学会协商",
        "guidance_points": "先讨论",
    }


def sections() -> list[dict]:
    return [
        {"section_code": "morning_games", "content": [group()]},
        {
            "section_code": "morning_talk",
            "content": {"topic": "周末见闻", "questions": "你去了哪里？"},
        },
        {
            "section_code": "group_activity",
            "content": {"theme": "秋天的树叶", "preparation": "放大镜"},
        },
        {
            "section_code": "post_group_games",
            "content": [
                {
                    "context_kind": "area",
                    "area": "美工区",
                    "games": [{"name": "折纸"}],
                }
            ],
        },
        {
            "section_code": "afternoon_outdoor",
            "content": {"area": "操场", "games": [{"name": "滚轮胎"}]},
        },
    ]


def summary() -> dict:
    return {
        "id": str(ACTIVITY_ID),
        "version_no": 2,
        "title": "秋天的树叶",
        "age_band": "middle",
        "summary": "用放大镜观察落叶",
        "tags": ["秋天", "科学"],
        "author_teacher_id": str(uuid4()),
        "author_name": "合成教师甲",
        "section_codes": [
            "morning_games",
            "morning_talk",
            "group_activity",
            "post_group_games",
            "afternoon_outdoor",
        ],
        "updated_at": "2026-11-29T08:00:00+00:00",
        "snippet": "…放大镜…",
    }


def detail() -> dict:
    return {
        **summary(),
        "teaching_tip": "提前收集落叶",
        "sections": [
            {
                "section_code": "morning_games",
                "section_title": "晨间活动",
                "content_schema_version": 1,
                "content": [group()],
            },
            {
                "section_code": "morning_talk",
                "section_title": "晨间谈话",
                "content_schema_version": 1,
                "content": {"topic": "周末见闻", "questions": "你去了哪里？"},
            },
            {
                "section_code": "group_activity",
                "section_title": "集体活动",
                "content_schema_version": 1,
                "content": {"theme": "秋天的树叶", "preparation": "放大镜"},
            },
            {
                "section_code": "post_group_games",
                "section_title": "活动后游戏",
                "content_schema_version": 1,
                "content": [
                    {
                        "context_kind": "area",
                        "area": "美工区",
                        "games": [{"name": "折纸"}],
                    }
                ],
            },
            {
                "section_code": "afternoon_outdoor",
                "section_title": "下午户外",
                "content_schema_version": 1,
                "content": {"area": "操场", "games": [{"name": "滚轮胎"}]},
            },
        ],
    }


class LibraryProxyAllowlistTests(unittest.TestCase):
    def test_only_the_five_library_endpoints_are_allowed(self):
        self.assertTrue(_endpoint_allowed("GET", "/library/activities"))
        self.assertTrue(
            _endpoint_allowed("GET", "/library/activities?q=%E6%A0%91%E5%8F%B6")
        )
        self.assertTrue(_endpoint_allowed("POST", "/library/activities"))
        self.assertTrue(
            _endpoint_allowed("GET", f"/library/activities/{ACTIVITY_ID}")
        )
        self.assertTrue(
            _endpoint_allowed(
                "GET", f"/library/activities/{ACTIVITY_ID}?version_no=2"
            )
        )
        self.assertTrue(
            _endpoint_allowed("PUT", f"/library/activities/{ACTIVITY_ID}")
        )
        self.assertTrue(
            _endpoint_allowed(
                "POST", f"/library/activities/{ACTIVITY_ID}/withdraw"
            )
        )
        # The idempotent auto-share route is an exact POST-only endpoint.
        self.assertTrue(
            _endpoint_allowed("POST", "/library/activities/auto-share")
        )
        for method, path in (
            ("DELETE", "/library/activities"),
            ("POST", f"/library/activities/{ACTIVITY_ID}"),
            ("GET", "/library/activities/{ACTIVITY_ID}/withdraw"),
            ("POST", f"/library/activities/{ACTIVITY_ID}?x=1"),
            ("GET", "/library/activities/not-a-uuid"),
            ("GET", "/library/activities/x/y/z"),
            ("GET", "/library/other"),
            ("GET", "/weekly/plans"),
            # auto-share is never a GET/PUT, never carries a query, and never
            # accepts an extra segment.
            ("GET", "/library/activities/auto-share"),
            ("PUT", "/library/activities/auto-share"),
            ("POST", "/library/activities/auto-share?x=1"),
            ("POST", "/library/activities/auto-share/extra"),
            ("POST", "/library/activities/auto-share/withdraw"),
        ):
            with self.subTest(method=method, path=path):
                self.assertFalse(_endpoint_allowed(method, path))
                self.assertFalse(library_endpoint_allowed(method, path))

    def test_query_string_only_on_get(self):
        self.assertTrue(
            library_endpoint_allowed("GET", "/library/activities?limit=5")
        )
        self.assertFalse(
            library_endpoint_allowed("POST", "/library/activities?limit=5")
        )


class LibraryProxyRelayTests(unittest.TestCase):
    def proxy(self) -> CollaborationProxy:
        proxy = CollaborationProxy("https://collab.example")
        proxy._token = "synthetic-bearer"
        return proxy

    def test_query_forwards_filters_and_returns_sanitized_list(self):
        proxy = self.proxy()
        calls = []

        def send(generation, bearer, method, path, payload):
            calls.append((method, path, payload))
            self.assertEqual(bearer, "synthetic-bearer")
            return {"items": [summary()], "total": 1}

        proxy._send = send  # type: ignore[method-assign]
        result = proxy.library_query(
            _query(q="树叶", age_band="middle", limit=10, offset=5)
        )
        self.assertIsInstance(result, LibraryActivityList)
        self.assertEqual(result.total, 1)
        method, path, payload = calls[0]
        self.assertEqual(method, "GET")
        self.assertIsNone(payload)
        self.assertTrue(path.startswith("/library/activities?"))
        self.assertIn("q=%E6%A0%91%E5%8F%B6", path)
        self.assertIn("age_band=middle", path)
        self.assertIn("limit=10", path)
        self.assertIn("offset=5", path)

    def test_detail_forwards_the_listed_version(self):
        proxy = self.proxy()
        calls = []

        def send(generation, bearer, method, path, payload):
            calls.append((method, path))
            return detail()

        proxy._send = send  # type: ignore[method-assign]
        result = proxy.library_activity(ACTIVITY_ID, 2)
        self.assertIsInstance(result, LibraryActivityDetail)
        self.assertEqual(result.version_no, 2)
        self.assertEqual(result.sections[0].section_code, "morning_games")
        self.assertEqual(
            calls[0], ("GET", f"/library/activities/{ACTIVITY_ID}?version_no=2")
        )

    def test_publish_and_update_send_only_the_allowlisted_body(self):
        proxy = self.proxy()
        calls = []

        def send(generation, bearer, method, path, payload):
            calls.append((method, path, payload))
            return detail()

        proxy._send = send  # type: ignore[method-assign]
        body = LibraryPublishIn(
            title="秋天的树叶",
            age_band="middle",
            summary="摘要",
            tags=["秋天"],
            teaching_tip="提示",
            sections=[LibrarySectionIn(**item) for item in sections()],
        )
        proxy.library_publish(body)
        method, path, payload = calls[0]
        self.assertEqual((method, path), ("POST", "/library/activities"))
        self.assertEqual(
            set(payload),
            {"title", "age_band", "summary", "tags", "teaching_tip", "sections"},
        )
        for section in payload["sections"]:
            self.assertEqual(
                set(section), {"section_code", "content"}
            )
        serialized = str(payload)
        for forbidden in ("group_id", "game_id", "daily_plan_id", "reflection"):
            self.assertNotIn(forbidden, serialized)

        proxy.library_update(
            ACTIVITY_ID, LibraryUpdateIn(**body.model_dump(), expected_version_no=2)
        )
        method, path, payload = calls[1]
        self.assertEqual((method, path), ("PUT", f"/library/activities/{ACTIVITY_ID}"))
        self.assertEqual(payload["expected_version_no"], 2)

    def test_auto_share_relays_the_share_key_and_publish_fields_only(self):
        """The idempotent share forwards the share key plus publish fields.

        No author/school/share-id field is ever sent: the server derives those
        from the authenticated teacher.  The route is POST .../auto-share.
        """
        proxy = self.proxy()
        calls = []

        def send(generation, bearer, method, path, payload):
            calls.append((method, path, payload))
            return detail()

        proxy._send = send  # type: ignore[method-assign]
        body = LibraryAutoShareIn(
            plan_id="plan-synthetic-1",
            share_rev=3,
            title="秋天的树叶",
            age_band="middle",
            sections=[LibrarySectionIn(**item) for item in sections()],
        )
        proxy.library_auto_share(body)
        method, path, payload = calls[0]
        self.assertEqual((method, path), ("POST", "/library/activities/auto-share"))
        self.assertEqual(payload["plan_id"], "plan-synthetic-1")
        self.assertEqual(payload["share_rev"], 3)
        for forbidden in (
            "author_teacher_id",
            "school_id",
            "share_uid",
            "version_no",
        ):
            self.assertNotIn(forbidden, payload)

    def test_withdraw_returns_typed_result(self):
        proxy = self.proxy()
        calls = []

        def send(generation, bearer, method, path, payload):
            calls.append((method, path, payload))
            return {
                "id": str(ACTIVITY_ID),
                "status": "withdrawn",
                "withdrawn_at": "2026-11-29T09:00:00+00:00",
            }

        proxy._send = send  # type: ignore[method-assign]
        result = proxy.library_withdraw(ACTIVITY_ID)
        self.assertIsInstance(result, LibraryWithdrawOut)
        self.assertEqual(result.status, "withdrawn")
        self.assertEqual(
            calls[0],
            ("POST", f"/library/activities/{ACTIVITY_ID}/withdraw", None),
        )

    def test_unrecognized_upstream_payload_is_rejected(self):
        proxy = self.proxy()
        proxy._send = lambda *args, **kwargs: {  # type: ignore[method-assign]
            "items": [{"id": str(ACTIVITY_ID)}],
            "total": 1,
            "extra": "x",
        }
        with self.assertRaises(Exception) as caught:
            proxy.library_query(_query())
        self.assertEqual(
            getattr(caught.exception, "code", None),
            "COLLABORATION_UPSTREAM_INVALID",
        )

    def test_local_identities_cannot_smuggle_through_section_content(self):
        with self.assertRaises(ValidationError):
            LibrarySectionIn(
                section_code="morning_games",
                content=[{**group(), "group_id": "local-1"}],
            )
        with self.assertRaises(ValidationError):
            LibrarySectionIn(
                section_code="group_activity",
                content={"theme": "主题", "reflection": "反思"},
            )

    def test_section_shape_must_match_its_code(self):
        with self.assertRaises(ValidationError):
            LibrarySectionIn(
                section_code="morning_games", content={"topic": "话题"}
            )
        with self.assertRaises(ValidationError):
            LibrarySectionIn(
                section_code="morning_talk", content=[group()]
            )

    def test_explicit_null_author_accepted_for_mixed_page_and_detail_but_bad_shape_rejected(self):
        proxy = self.proxy()
        normal = summary()
        anonymous = {
            **summary(),
            "id": str(uuid4()),
            "author_teacher_id": None,
            "author_name": "已重置的教师",
        }
        proxy._send = lambda *args, **kwargs: {  # type: ignore[method-assign]
            "items": [normal, anonymous],
            "total": 2,
        }
        listed = proxy.library_query(_query())
        self.assertEqual(listed.total, 2)
        self.assertEqual(
            listed.items[0].author_teacher_id,
            UUID(normal["author_teacher_id"]),
        )
        self.assertIsNone(listed.items[1].author_teacher_id)
        self.assertEqual(listed.items[1].author_name, "已重置的教师")
        self.assertEqual(
            listed.items[1].section_codes, normal["section_codes"]
        )

        anonymous_detail = {
            **detail(),
            "author_teacher_id": None,
            "author_name": "已重置的教师",
        }
        proxy._send = lambda *args, **kwargs: anonymous_detail  # type: ignore[method-assign]
        opened = proxy.library_activity(ACTIVITY_ID)
        self.assertIsNone(opened.author_teacher_id)
        self.assertEqual(opened.author_name, "已重置的教师")
        self.assertEqual(
            opened.sections[0].section_code, "morning_games"
        )
        self.assertEqual(opened.sections[0].content[0]["games"][0]["name"], "建构游戏")

        missing = dict(summary())
        missing.pop("author_teacher_id")
        proxy._send = lambda *args, **kwargs: {  # type: ignore[method-assign]
            "items": [missing],
            "total": 1,
        }
        with self.assertRaises(Exception) as caught:
            proxy.library_query(_query())
        self.assertEqual(
            getattr(caught.exception, "code", None),
            "COLLABORATION_UPSTREAM_INVALID",
        )
        self.assertEqual(
            getattr(caught.exception, "status_code", None), 502
        )
        missing_detail = dict(detail())
        missing_detail.pop("author_teacher_id")
        proxy._send = lambda *args, **kwargs: missing_detail  # type: ignore[method-assign]
        with self.assertRaises(Exception) as caught_detail:
            proxy.library_activity(ACTIVITY_ID)
        self.assertEqual(
            getattr(caught_detail.exception, "code", None),
            "COLLABORATION_UPSTREAM_INVALID",
        )
        for bad in (123, "", "not-a-uuid", [], {}):
            bad_summary = {**summary(), "author_teacher_id": bad}
            proxy._send = lambda *args, _bad=bad_summary, **kwargs: {  # type: ignore[method-assign]
                "items": [_bad],
                "total": 1,
            }
            with self.assertRaises(Exception) as caught_bad:
                proxy.library_query(_query())
            self.assertEqual(
                getattr(caught_bad.exception, "code", None),
                "COLLABORATION_UPSTREAM_INVALID",
            )


def _query(**overrides):
    from app.local.library_proxy import LibraryQueryIn

    payload = {"limit": 20, "offset": 0}
    payload.update(overrides)
    return LibraryQueryIn(**payload)


def _app_with_library(proxy=None) -> FastAPI:
    """Minimal app carrying the local error envelope used by the real app."""
    from fastapi.responses import JSONResponse

    from app.local.errors import LocalError

    app = FastAPI()
    if proxy is not None:
        app.state.collaboration_proxy = proxy
    app.include_router(library_router)

    @app.exception_handler(LocalError)
    async def _local_error(_request, exc: LocalError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    return app


class LibraryRouterMountingTests(unittest.TestCase):
    def test_real_routes_are_mounted(self):
        app = _app_with_library(_FakeProxy())
        status, listed = _request(
            app,
            "GET",
            "/api/local/collaboration/library/activities?q=%E6%A0%91%E5%8F%B6",
        )
        self.assertEqual(status, 200, listed)
        self.assertEqual(listed["total"], 1)
        status, opened = _request(
            app,
            "GET",
            f"/api/local/collaboration/library/activities/{ACTIVITY_ID}",
        )
        self.assertEqual(status, 200, opened)
        self.assertEqual(opened["id"], str(ACTIVITY_ID))
        status, published = _request(
            app,
            "POST",
            "/api/local/collaboration/library/activities",
            {
                "title": "秋天的树叶",
                "age_band": "middle",
                "sections": [
                    {
                        "section_code": "morning_talk",
                        "content": {"topic": "话题"},
                    }
                ],
            },
        )
        self.assertEqual(status, 200, published)
        status, withdrawn = _request(
            app,
            "POST",
            f"/api/local/collaboration/library/activities/{ACTIVITY_ID}/withdraw",
        )
        self.assertEqual(status, 200, withdrawn)
        self.assertEqual(withdrawn["status"], "withdrawn")

        paths = {
            (tuple(sorted(getattr(route, "methods", set()))), route.path)
            for route in library_router.routes
        }
        self.assertIn(
            (("GET",), "/api/local/collaboration/library/activities"), paths
        )
        self.assertIn(
            (
                ("POST",),
                "/api/local/collaboration/library/activities/{activity_id}/withdraw",
            ),
            paths,
        )

    def test_unknown_activity_id_is_422_not_a_500(self):
        app = _app_with_library(_FakeProxy())
        status, body = _request(
            app,
            "GET",
            "/api/local/collaboration/library/activities/not-a-uuid",
        )
        self.assertEqual(status, 422, body)

    def test_missing_proxy_is_a_sanitized_503(self):
        app = _app_with_library()
        status, body = _request(
            app, "GET", "/api/local/collaboration/library/activities"
        )
        self.assertEqual(status, 503, body)
        self.assertEqual(
            body["error"]["code"], "COLLABORATION_NOT_CONFIGURED"
        )


class _FakeProxy:
    def library_query(self, query):
        return LibraryActivityList.model_validate(
            {"items": [summary()], "total": 1}
        )

    def library_activity(self, activity_id, version_no=None):
        return LibraryActivityDetail.model_validate(detail())

    def library_publish(self, data):
        return LibraryActivityDetail.model_validate(detail())

    def library_update(self, activity_id, data):
        return LibraryActivityDetail.model_validate(detail())

    def library_withdraw(self, activity_id):
        return LibraryWithdrawOut.model_validate(
            {
                "id": str(activity_id),
                "status": "withdrawn",
                "withdrawn_at": "2026-11-29T09:00:00+00:00",
            }
        )


if __name__ == "__main__":
    unittest.main()
