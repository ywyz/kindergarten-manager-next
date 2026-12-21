from __future__ import annotations

import json
import unittest
from datetime import date

from support import (
    CLASS_A1,
    EVENT_LOOP,
    HOST,
    ORIGIN,
    SESSION_COOKIE_NAME,
    TERM_1,
    WEEK_1,
    ASGIClient,
    FakeClock,
    FakeUpstream,
    ServerTestCase,
    UpstreamInvalid,
    UpstreamResponse,
    UpstreamTimeout,
    UpstreamUnavailable,
    blank_content,
    new_id,
    week_dates_for,
    week_path,
)

from web_gateway.errors import ApiError
from web_gateway.service import GatewayService


class SessionHardeningTests(ServerTestCase):
    def test_expired_sessions_reaped_on_access_and_login(self):
        clock = FakeClock()
        upstream = FakeUpstream(clock=clock)
        service = GatewayService(
            transport=upstream, clock=clock, session_ttl_seconds=10.0
        )
        sid1, rec1 = service._create_session("upstream-secret-one", None)
        self.assertNotIn("upstream-secret-one", repr(rec1))
        self.assertNotIn(rec1.csrf, repr(rec1))
        clock.advance(5)
        sid2, rec2 = service._create_session("upstream-secret-two", None)
        self.assertEqual(set(service._sessions), {sid1, sid2})
        clock.advance(6)
        _, active = service.require_session(sid2)
        self.assertIs(active, rec2)
        self.assertEqual(set(service._sessions), {sid2})
        clock.advance(5)
        sid3, _ = service._create_session("upstream-secret-three", None)
        self.assertEqual(set(service._sessions), {sid3})

    def test_session_checked_before_save_and_confirm_writes(self):
        clock = FakeClock()
        upstream = FakeUpstream(clock=clock)
        service = GatewayService(
            transport=upstream, clock=clock, session_ttl_seconds=10.0
        )
        body = json.dumps({"code": "join-a"}).encode()
        sid, rec, _ = EVENT_LOOP.run_until_complete(service.login(body, None))
        ctx, week_dates = EVENT_LOOP.run_until_complete(
            service.resolve_week(
                sid, rec, CLASS_A1, TERM_1, WEEK_1, date.fromisoformat(WEEK_1)
            )
        )
        clock.advance(10)
        save_body = json.dumps(
            {
                "request_id": new_id(),
                "expected_version": 0,
                "content": blank_content(),
            }
        ).encode()
        with self.assertRaises(ApiError) as caught:
            EVENT_LOOP.run_until_complete(
                service.save_week(
                    sid,
                    rec,
                    ctx,
                    CLASS_A1,
                    TERM_1,
                    WEEK_1,
                    week_dates,
                    save_body,
                )
            )
        self.assertEqual(caught.exception.status_code, 401)
        self.assertEqual(upstream.calls_matching("POST", "/save"), [])
        confirm_body = json.dumps(
            {"request_id": new_id(), "expected_version": 1}
        ).encode()
        with self.assertRaises(ApiError) as caught_confirm:
            EVENT_LOOP.run_until_complete(
                service.confirm_week(
                    sid, rec, ctx, CLASS_A1, TERM_1, WEEK_1, confirm_body
                )
            )
        self.assertEqual(caught_confirm.exception.status_code, 401)
        self.assertEqual(upstream.calls_matching("POST", "/confirm"), [])

    def test_non_ascii_and_duplicate_csrf_rejected(self):
        tab = self.login_tab("join-a")
        weird = tab.get(
            week_path(),
            csrf=None,
            headers=[("X-CSRF-Token", "é")],
        )
        self.assert_detail_error(weird, 403)
        duplicate = tab.get(
            week_path(),
            csrf=None,
            headers=[
                ("X-CSRF-Token", tab.csrf),
                ("X-CSRF-Token", tab.csrf),
            ],
        )
        self.assert_detail_error(duplicate, 403)
        self.assertEqual(self.get_week(tab).status_code, 200)

    def test_unexpected_and_upstream_errors_are_sanitized(self):
        tab = self.login_tab("join-a")
        self.upstream.script(RuntimeError("SENSITIVE-EXCEPTION-TEXT"))
        response = tab.get(week_path())
        self.assert_detail_error(response, 500)
        self.assertNotIn("SENSITIVE-EXCEPTION-TEXT", response.text())
        self.assertEqual(self.get_week(tab).status_code, 200)
        self.upstream.script(409)
        conflict = tab.get(week_path())
        detail = self.assert_detail_error(conflict, 409)
        self.assertNotIn("UPSTREAM-INTERNAL-MARKER", conflict.text())
        self.assertNotIn("UPSTREAM-INTERNAL-MARKER", detail)
        self.assertEqual(self.get_week(tab).status_code, 200)

    def test_upstream_failure_status_mapping(self):
        tab = self.login_tab("join-a")
        cases = [
            (UpstreamTimeout(), 504),
            (UpstreamUnavailable(), 503),
            (UpstreamInvalid(), 502),
            (UpstreamResponse(302, b""), 502),
            (UpstreamResponse(200, b"{bad"), 502),
            (409, 409),
            (422, 422),
            (403, 403),
            (404, 404),
            (500, 502),
            (503, 503),
            (504, 504),
        ]
        for item, expected in cases:
            with self.subTest(item=item, expected=expected):
                self.upstream.script(item)
                response = tab.get(week_path())
                self.assert_detail_error(response, expected)
                self.assertNotIn("UPSTREAM-INTERNAL-MARKER", response.text())
                self.assertNotIn("UPSTREAM-INTERNAL-MARKER", response.json()["detail"])
        self.assertEqual(self.get_week(tab).status_code, 200)
        self.upstream.script(401)
        self.assert_detail_error(tab.get(week_path()), 401)
        self.assert_detail_error(
            tab.get("/api/web/session", csrf=None), 401
        )

    def test_streamed_body_limit_and_chunked_write(self):
        tab = self.login_tab("join-a")
        client = ASGIClient(self.app, default_host=None)
        headers = [
            ("Host", HOST),
            ("Origin", ORIGIN),
            ("Cookie", f"{SESSION_COOKIE_NAME}={tab.cookie}"),
            ("X-CSRF-Token", tab.csrf),
            ("Content-Type", "application/json"),
        ]
        save_path = week_path(suffix="/save")
        too_declared = client.request(
            "POST",
            save_path,
            headers=headers + [("Content-Length", "999999999")],
            body=b"{}",
        )
        self.assert_detail_error(too_declared, 422)
        self.assertEqual(client.body_messages_delivered, 0)
        chunks = [b"x" * 30000 for _ in range(6)]
        too_large = client.request(
            "POST", save_path, headers=headers, chunks=chunks
        )
        self.assert_detail_error(too_large, 422)
        self.assertEqual(client.body_messages_delivered, 5)
        payload = json.dumps(
            {
                "request_id": new_id(),
                "expected_version": 0,
                "content": blank_content(),
            }
        ).encode("utf-8")
        ok = client.request(
            "POST",
            save_path,
            headers=headers,
            chunks=[payload[:17], payload[17:]],
        )
        self.assertEqual(ok.status_code, 200, ok.text())
        self.assertEqual(client.body_messages_delivered, 2)
        self.assert_week_shape(ok.json())
        self.assertEqual(ok.json()["version"], 1)

    def test_session_checked_before_class_bind(self):
        clock = FakeClock()
        upstream = FakeUpstream(clock=clock)
        service = GatewayService(
            transport=upstream, clock=clock, session_ttl_seconds=10.0
        )
        sid, rec, _ = EVENT_LOOP.run_until_complete(
            service.login(json.dumps({"code": "join-u"}).encode(), None)
        )
        clock.advance(10)
        with self.assertRaises(ApiError) as caught:
            EVENT_LOOP.run_until_complete(
                service.bind_class(
                    sid,
                    rec,
                    json.dumps({"class_id": CLASS_A1}).encode(),
                )
            )
        self.assertEqual(caught.exception.status_code, 401)
        self.assertEqual(upstream.calls_matching("PUT", "/me/class"), [])
