from __future__ import annotations

import unittest

from support import (
    CLASS_A1,
    CLASS_A2,
    FIXTURE_DIST,
    HOST,
    ORIGIN,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    TEACHER_A,
    TEACHER_B,
    TEACHER_C,
    TERM_1,
    TERM_2,
    WEEK_1,
    ASGIClient,
    ServerTestCase,
    Tab,
    create_app,
    new_id,
    week_path,
)


class SessionAndContextTests(ServerTestCase):
    def test_login_context_shape_order_and_cookie(self):
        tab = self.new_tab()
        response = self.login(tab, "join-a")
        self.assert_no_store_json(response)
        payload = response.json()
        self.assertEqual(payload["teacher_id"], TEACHER_A)
        self.assertEqual(payload["name"], "林老师")
        self.assertEqual(payload["school"], "向日葵幼儿园")
        self.assertEqual(payload["class_id"], CLASS_A1)
        self.assertEqual(payload["class_name"], "中一班")
        self.assertEqual(
            [
                (item["class_id"], item["display_name"])
                for item in payload["classes"]
            ],
            [(CLASS_A1, "中一班"), (CLASS_A2, "中二班")],
        )
        self.assertEqual(
            [term["term_id"] for term in payload["terms"]],
            [TERM_1, TERM_2],
        )
        self.assertEqual(payload["terms"][0]["start_date"], "2026-08-31")
        self.assertEqual(payload["terms"][0]["end_date"], "2027-01-29")
        self.assertEqual(payload["terms"][1]["start_date"], "2027-02-22")
        self.assertEqual(payload["terms"][1]["end_date"], "2027-06-25")
        self.assertNotIn("synthetic-upstream-token", response.text())
        self.assertNotIn("join-a", response.text())
        cookies = response.get_all("set-cookie")
        self.assertEqual(len(cookies), 1)
        compact = cookies[0].lower().replace(" ", "")
        self.assertIn("httponly", compact)
        self.assertIn("secure", compact)
        self.assertIn("samesite=strict", compact)
        self.assertIn("path=/", compact)
        self.assertNotIn("domain=", compact)
        self.assertTrue(tab.cookie)
        self.assertNotIn("join-a", cookies[0])
        self.assertEqual(
            [
                (method, path)
                for method, path, _, _ in self.upstream.calls[:5]
            ],
            [
                ("POST", "/api/collaboration/redeem"),
                ("GET", "/api/collaboration/me"),
                ("GET", "/api/collaboration/classes"),
                ("GET", "/api/collaboration/me/class"),
                ("GET", "/api/collaboration/me/class/promotion"),
            ],
        )
        self.assertEqual(self.upstream.calls[0][3], {"code": "join-a"})
        self.assertTrue(
            all("join-a" not in path for _, path, _, _ in self.upstream.calls)
        )
        self.assertTrue(
            all(
                "synthetic-upstream-token" not in path
                for _, path, _, _ in self.upstream.calls
            )
        )

    def test_get_session_needs_no_csrf_and_rechecks_upstream(self):
        tab = self.login_tab("join-a")
        login_payload = self.login(self.new_tab(), "join-b").json()
        self.assertEqual(login_payload["teacher_id"], TEACHER_B)
        self.assertNotEqual(login_payload["csrf"], tab.csrf)
        before = len(self.upstream.calls)
        response = tab.get("/api/web/session", csrf=None, origin=None)
        self.assertEqual(response.status_code, 200, response.text())
        self.assert_no_store_json(response)
        payload = response.json()
        self.assert_context(payload)
        self.assertEqual(payload["teacher_id"], TEACHER_A)
        self.assertEqual(payload["csrf"], tab.csrf)
        tail = [
            (method, path)
            for method, path, _, _ in self.upstream.calls[before:]
        ]
        self.assertEqual(
            tail,
            [
                ("GET", "/api/collaboration/me"),
                ("GET", "/api/collaboration/classes"),
                ("GET", "/api/collaboration/me/class"),
                ("GET", "/api/collaboration/me/class/promotion"),
            ],
        )
        no_cookie = self.new_tab().get("/api/web/session", origin=None)
        self.assert_detail_error(no_cookie, 401)
        evil = tab.get("/api/web/session", origin="https://evil.example")
        self.assert_detail_error(evil, 403)


    def test_failed_login_preserves_session_and_does_not_echo(self):
        tab = self.login_tab("join-a")
        old_cookie, old_csrf = tab.cookie, tab.csrf
        failed = tab.post(
            "/api/web/session", {"code": "wrong-code"}
        )
        detail = self.assert_detail_error(failed, 401)
        self.assertNotIn("wrong-code", detail)
        self.assertNotIn("wrong-code", failed.text())
        self.assertTrue(
            all("wrong-code" not in call[1] for call in self.upstream.calls)
        )
        self.assertEqual(failed.get_all("set-cookie"), [])
        self.assertEqual(tab.cookie, old_cookie)
        self.assertEqual(tab.csrf, old_csrf)
        self.assertEqual(
            tab.get("/api/web/session", csrf=None).status_code, 200
        )
        reused = tab.post("/api/web/session", {"code": "join-a"})
        self.assert_detail_error(reused, 401)
        self.assertEqual(tab.cookie, old_cookie)
        self.assertEqual(
            tab.get("/api/web/session", csrf=None).status_code, 200
        )
        bad_bodies = [
            {"code": ""},
            {"code": "   "},
            {"code": 1},
            {"code": None},
            {"code": "join-b", "extra": True},
            {},
            [],
            b"{not-json",
            b'{"code":"join-b","code":"join-c"}',
        ]
        for body in bad_bodies:
            with self.subTest(body=body):
                response = tab.post("/api/web/session", body)
                self.assert_detail_error(response, 422)
                self.assertEqual(response.get_all("set-cookie"), [])
                self.assertEqual(tab.cookie, old_cookie)
                self.assertEqual(tab.csrf, old_csrf)
        wrong_ct = tab.post(
            "/api/web/session",
            b'{"code":"join-b"}',
            headers=[("Content-Type", "text/plain")],
        )
        self.assert_detail_error(wrong_ct, 422)
        self.assertEqual(
            tab.get("/api/web/session", csrf=None).status_code, 200
        )
        fresh = self.new_tab()
        origin_cases = [
            {"origin": None},
            {"origin": "https://evil.example"},
            {
                "headers": [
                    ("Origin", ORIGIN),
                    ("Origin", "https://evil.example"),
                ]
            },
        ]
        for kwargs in origin_cases:
            with self.subTest(kwargs=kwargs):
                response = fresh.post(
                    "/api/web/session", {"code": "join-b"}, **kwargs
                )
                self.assert_detail_error(response, 403)
                self.assertEqual(response.get_all("set-cookie"), [])
                self.assertNotIn(
                    "access-control-allow-origin", response.headers
                )
        self.assertIsNone(fresh.cookie)
        bad_host = fresh.post(
            "/api/web/session",
            {"code": "join-b"},
            headers=[
                ("Host", "evil.example"),
                ("X-Forwarded-Host", "127.0.0.1:8443"),
            ],
        )
        self.assert_detail_error(bad_host, 400)
        forwarded = self.new_tab()
        self.login(
            forwarded,
            "join-b",
            headers=[
                ("X-Forwarded-Host", "evil.example"),
                ("X-Forwarded-Proto", "http"),
                ("Forwarded", "host=evil.example"),
            ],
        )
        self.assertTrue(forwarded.cookie)

    def test_session_expiry_and_upstream_token_invalidation(self):
        tab = self.login_tab("join-a")
        self.clock.advance(SESSION_TTL_SECONDS - 0.5)
        self.assertEqual(
            tab.get("/api/web/session", csrf=None).status_code, 200
        )
        self.clock.advance(0.5)
        self.assert_detail_error(
            tab.get("/api/web/session", csrf=None), 401
        )
        self.assert_detail_error(tab.get(week_path()), 401)
        self.assert_detail_error(tab.delete("/api/web/session"), 401)
        fresh = self.login_tab("recovery-a")
        self.assertNotEqual(fresh.cookie, tab.cookie)
        self.assertNotEqual(fresh.csrf, tab.csrf)
        token = next(
            call[2]
            for call in reversed(self.upstream.calls)
            if call[1].endswith("/me") and call[2] is not None
        )
        self.upstream.expire_token(token)
        failed = fresh.get("/api/web/session", csrf=None)
        self.assert_detail_error(failed, 401)
        before = len(self.upstream.calls)
        again = fresh.get("/api/web/session", csrf=None)
        self.assert_detail_error(again, 401)
        self.assertEqual(len(self.upstream.calls), before)
        self.assert_detail_error(fresh.get(week_path()), 401)

    def test_logout_is_local_only_and_restart_requires_relogin(self):
        tab_a1 = self.login_tab("join-a")
        tab_a2 = self.login_tab("recovery-a")
        tab_b = self.login_tab("join-b")
        old_cookie = tab_a1.cookie
        before = len(self.upstream.calls)
        out = tab_a1.delete("/api/web/session")
        self.assertEqual(out.status_code, 204, out.text())
        self.assertEqual(out.body, b"")
        self.assertEqual(out.headers.get("cache-control"), "no-store")
        cookies = out.get_all("set-cookie")
        self.assertEqual(len(cookies), 1)
        compact = cookies[0].lower().replace(" ", "")
        for attr in ("httponly", "secure", "samesite=strict", "path=/", "max-age=0"):
            self.assertIn(attr, compact)
        self.assertTrue(cookies[0].startswith(f"{SESSION_COOKIE_NAME}=;"))
        self.assertEqual(len(self.upstream.calls), before)
        self.assertFalse(
            any(
                "revoke" in call[1] or "start-over" in call[1]
                for call in self.upstream.calls
            )
        )
        self.assert_detail_error(
            tab_a1.get("/api/web/session", csrf=None, cookie=old_cookie), 401
        )
        self.assertEqual(
            tab_a2.get("/api/web/session", csrf=None).status_code, 200
        )
        self.assertEqual(
            tab_b.get("/api/web/session", csrf=None).status_code, 200
        )
        self.assert_detail_error(
            tab_a1.delete("/api/web/session", cookie=old_cookie), 401
        )
        app2 = create_app(
            clock=self.clock,
            session_ttl_seconds=SESSION_TTL_SECONDS,
            transport=self.upstream,
            frontend_dir=FIXTURE_DIST,
            allowed_origin=ORIGIN,
        )
        restarted = Tab(app2, origin=ORIGIN, host=HOST)
        restarted.cookie = tab_b.cookie
        restarted.csrf = tab_b.csrf
        self.assert_detail_error(
            restarted.get("/api/web/session", csrf=None), 401
        )
        fresh = Tab(app2, origin=ORIGIN, host=HOST)
        response = fresh.post(
            "/api/web/session", {"code": "recovery-b"}
        )
        self.assertEqual(response.status_code, 200, response.text())
        self.assert_context(response.json())
        self.assertEqual(response.json()["teacher_id"], TEACHER_B)
        self.assertEqual(
            tab_b.get("/api/web/session", csrf=None).status_code, 200
        )
