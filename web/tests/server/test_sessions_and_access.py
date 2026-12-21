from __future__ import annotations

import socket
import unittest
import urllib.request

from support import (
    ALLOWED_ORIGIN,
    GAME_KEYS,
    SESSION_PATH,
    SESSION_TTL_SECONDS,
    WEEK_DAYS,
    WEEK_PATH,
    ServerTestCase,
    blank_content,
    new_id,
)


class SessionAndAccessTests(ServerTestCase):
    def test_entry_module_and_network_guard(self):
        import app as entry

        self.assertTrue(callable(entry.create_app))
        self.assertIsNotNone(entry.app)
        self.assertEqual(entry.ALLOWED_ORIGIN, "http://127.0.0.1:5178")
        with self.assertRaises(AssertionError):
            socket.create_connection(("127.0.0.1", 9), timeout=0.01)
        with self.assertRaises(AssertionError):
            socket.getaddrinfo("example.invalid", 80)
        with self.assertRaises(AssertionError):
            urllib.request.urlopen("http://127.0.0.1:9/")

    def test_session_shape_identities_and_distinct_tokens(self):
        first = self.login("a", origin=ALLOWED_ORIGIN)
        payload = first.json()
        self.assertEqual(
            set(payload),
            {"token", "teacher", "name", "school", "class_name"},
        )
        self.assertEqual(payload["teacher"], "a")
        self.assertEqual(payload["name"], "林老师")
        self.assertEqual(payload["school"], "向日葵幼儿园")
        self.assertEqual(payload["class_name"], "中一班")
        self.assertGreaterEqual(len(payload["token"]), 32)
        self.assert_no_store_json(first)
        self.assertNotIn("set-cookie", first.headers)
        second = self.login("a").json()
        self.assertNotEqual(payload["token"], second["token"])
        teacher_b = self.login("b").json()
        self.assertEqual(teacher_b["teacher"], "b")
        self.assertEqual(teacher_b["name"], "陈老师")
        self.assertEqual(teacher_b["school"], "向日葵幼儿园")
        self.assertEqual(teacher_b["class_name"], "中一班")
        teacher_c = self.login("c").json()
        self.assertEqual(teacher_c["teacher"], "c")
        self.assertEqual(teacher_c["school"], "向日葵幼儿园")
        self.assertNotEqual(teacher_c["class_name"], "中一班")
        teacher_d = self.login("d").json()
        self.assertEqual(teacher_d["teacher"], "d")
        self.assertNotEqual(teacher_d["school"], "向日葵幼儿园")

    def test_session_validation_rejects_unknown_teacher_and_extras(self):
        bad_bodies = [
            {"teacher": "e"},
            {"teacher": "A"},
            {"teacher": "a", "extra": True},
            {"teacher": None},
            {"teacher": 1},
            {},
            [],
        ]
        for body in bad_bodies:
            with self.subTest(body=body):
                response = self.client.post(SESSION_PATH, body)
                self.assert_validation_error(response)
        malformed = self.client.post(SESSION_PATH, b"{")
        self.assert_validation_error(malformed)

    def test_authorization_header_requirements(self):
        response = self.client.get(WEEK_PATH)
        detail = self.assert_detail_error(response, 401)
        self.assertTrue(detail)
        self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assert_detail_error(
            self.client.get(WEEK_PATH, token="not-a-token"), 401
        )
        malformed_headers = [
            [("Authorization", "Token abc")],
            [("Authorization", "Bearer")],
            [("Authorization", "Bearer ")],
            [("Authorization", "Basic abc")],
            [("Authorization", "Bearer abc def")],
            [("Authorization", "Bearer a"), ("Authorization", "Bearer a")],
            [("Authorization", "Bearer a"), ("Authorization", "Bearer b")],
        ]
        for headers in malformed_headers:
            with self.subTest(headers=headers):
                response = self.client.get(WEEK_PATH, headers=headers)
                self.assert_detail_error(response, 401)
        no_auth_bad_body = self.client.post(WEEK_PATH + "/save", {"bad": 1})
        self.assert_detail_error(no_auth_bad_body, 401)
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/operations/" + new_id()), 401
        )
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/confirmations/" + new_id()), 401
        )
        self.assert_detail_error(self.client.delete(SESSION_PATH), 401)

    def test_logout_only_current_session(self):
        token_a1 = self.login_token("a")
        token_a2 = self.login_token("a")
        token_b = self.login_token("b")
        response = self.client.delete(SESSION_PATH, token=token_a1)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.body, b"")
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assert_detail_error(self.client.get(WEEK_PATH, token=token_a1), 401)
        self.get_week(token_a2)
        self.get_week(token_b)
        self.assert_detail_error(
            self.client.delete(SESSION_PATH, token=token_a1), 401
        )

    def test_logout_invalidates_every_route_for_that_token(self):
        token = self.login_token("a")
        self.assertEqual(
            self.client.delete(SESSION_PATH, token=token).status_code, 204
        )
        body = {
            "request_id": new_id(),
            "expected_version": 1,
            "content": blank_content(),
        }
        self.assert_detail_error(
            self.client.post(WEEK_PATH + "/save", body, token=token), 401
        )
        self.assert_detail_error(
            self.client.post(
                WEEK_PATH + "/confirm",
                {"request_id": new_id(), "expected_version": 1},
                token=token,
            ),
            401,
        )
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/operations/" + new_id(), token=token),
            401,
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/confirmations/" + new_id(), token=token
            ),
            401,
        )
        token2 = self.login_token("a")
        saved, _ = self.save(token2, blank_content(), 1)
        self.assertEqual(saved.json()["version"], 2)

    def test_session_expiry_boundary_and_reauthentication(self):
        token = self.login_token("a")
        self.clock.advance(SESSION_TTL_SECONDS - 0.5)
        self.get_week(token)
        self.clock.advance(0.5)
        self.assert_detail_error(self.client.get(WEEK_PATH, token=token), 401)
        self.assert_detail_error(self.client.get(WEEK_PATH, token=token), 401)
        self.assert_detail_error(
            self.client.delete(SESSION_PATH, token=token), 401
        )
        self.assert_detail_error(
            self.client.post(
                WEEK_PATH + "/save",
                {
                    "request_id": new_id(),
                    "expected_version": 1,
                    "content": blank_content(),
                },
                token=token,
            ),
            401,
        )
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/operations/" + new_id(), token=token),
            401,
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/confirmations/" + new_id(), token=token
            ),
            401,
        )
        fresh = self.login_token("a")
        self.assertNotEqual(fresh, token)
        self.get_week(fresh)
        self.assert_detail_error(self.client.get(WEEK_PATH, token=token), 401)

    def test_origin_rules_for_session_and_writes(self):
        ok = self.login("a", origin=ALLOWED_ORIGIN)
        token = ok.json()["token"]
        bad_origins = [
            "http://evil.example",
            "http://localhost:5178",
            "https://127.0.0.1:5178",
            "http://127.0.0.1:5179",
            "http://127.0.0.1:8018",
            "null",
            "http://127.0.0.1:5178.evil.example",
            "",
        ]
        for origin in bad_origins:
            with self.subTest(origin=origin):
                response = self.client.post(
                    SESSION_PATH, {"teacher": "a"}, origin=origin
                )
                self.assert_detail_error(response, 403)
                self.assertNotIn(
                    "access-control-allow-origin", response.headers
                )
        duplicate = self.client.post(
            SESSION_PATH,
            {"teacher": "a"},
            headers=[
                ("Origin", ALLOWED_ORIGIN),
                ("Origin", "http://evil.example"),
            ],
        )
        self.assert_detail_error(duplicate, 403)
        self.assert_detail_error(
            self.client.delete(SESSION_PATH, token=token, origin="http://evil.example"),
            403,
        )
        self.get_week(token)
        self.assert_detail_error(
            self.client.get(WEEK_PATH, token=token, origin="http://evil.example"),
            403,
        )
        save_body = {
            "request_id": new_id(),
            "expected_version": 1,
            "content": blank_content(),
        }
        self.assert_detail_error(
            self.client.post(
                WEEK_PATH + "/save",
                save_body,
                token=token,
                origin="https://127.0.0.1:5178",
            ),
            403,
        )
        self.assertEqual(self.get_week(token).json()["version"], 1)
        self.assert_detail_error(
            self.client.post(
                WEEK_PATH + "/confirm",
                {"request_id": new_id(), "expected_version": 1},
                token=token,
                origin="http://evil.example",
            ),
            403,
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/operations/" + new_id(),
                token=token,
                origin="http://evil.example",
            ),
            403,
        )
        proxy_headers = [
            ("X-Forwarded-For", "127.0.0.1"),
            ("X-Forwarded-Proto", "http"),
            ("X-Forwarded-Host", "127.0.0.1:5178"),
            ("Host", "127.0.0.1:5178"),
        ]
        proxied = self.client.post(
            WEEK_PATH + "/save",
            save_body,
            token=token,
            origin=ALLOWED_ORIGIN,
            headers=proxy_headers,
        )
        self.assertEqual(proxied.status_code, 200, proxied.text())
        self.assertEqual(proxied.json()["version"], 2)
        no_origin = self.client.post(
            WEEK_PATH + "/confirm",
            {"request_id": new_id(), "expected_version": 2},
            token=token,
        )
        self.assertEqual(no_origin.status_code, 200, no_origin.text())
        self.assertEqual(no_origin.json()["confirmation_version"], 1)

    def test_initial_week_read_shape(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        response = self.get_week(token_a)
        self.assert_no_store_json(response)
        self.assertIn("中一班".encode("utf-8"), response.body)
        week = response.json()
        self.assertEqual(
            set(week),
            {
                "class_id",
                "term_id",
                "week_start",
                "class_name",
                "term_name",
                "version",
                "content",
                "confirmations",
            },
        )
        self.assertEqual(week["class_id"], "sun-1")
        self.assertEqual(week["term_id"], "autumn-26")
        self.assertEqual(week["week_start"], "2026-12-21")
        self.assertEqual(week["class_name"], "中一班")
        self.assertIn("2026", week["term_name"])
        self.assertIn("第一学期", week["term_name"])
        self.assertEqual(week["version"], 1)
        self.assertEqual(week["confirmations"], [])
        week_b = self.get_week(token_b).json()
        self.assertEqual(week_b["content"], week["content"])
        self.assertEqual(week_b["version"], 1)

    def test_initial_synthetic_content_is_valid_and_winter_like(self):
        week = self.get_week(self.login_token("a")).json()
        content = week["content"]
        self.assertEqual(set(content), {"days", "games"})
        days = content["days"]
        self.assertEqual(len(days), 5)
        self.assertEqual(tuple(day["date"] for day in days), WEEK_DAYS)
        for day in days:
            self.assertEqual(
                set(day),
                {"date", "morning_talk_topic", "group_activity_theme"},
            )
            self.assertIsInstance(day["morning_talk_topic"], str)
            self.assertIsInstance(day["group_activity_theme"], str)
            self.assertLessEqual(len(day["morning_talk_topic"]), 2000)
            self.assertLessEqual(len(day["group_activity_theme"]), 2000)
        self.assertEqual(days[0]["morning_talk_topic"], "")
        day_text = "".join(
            day["morning_talk_topic"] + day["group_activity_theme"]
            for day in days
        )
        self.assertIn("冬", day_text)
        self.assertTrue(any(not day["morning_talk_topic"] for day in days))
        games = content["games"]
        self.assertEqual(set(games), set(GAME_KEYS))
        for key in GAME_KEYS:
            slot = games[key]
            if slot is None:
                continue
            self.assertEqual(set(slot), {"name", "date"})
            self.assertIsInstance(slot["name"], str)
            self.assertTrue(slot["name"].strip())
            self.assertLessEqual(len(slot["name"]), 200)
            self.assertTrue(slot["date"] is None or slot["date"] in WEEK_DAYS)
        self.assertTrue(any(value is None for value in games.values()))
        game_text = "".join(
            slot["name"] for slot in games.values() if slot is not None
        )
        self.assertIn("冬", game_text)

    def test_cross_class_and_other_garden_are_forbidden(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        token_c = self.login_token("c")
        token_d = self.login_token("d")
        self.get_week(token_a)
        self.get_week(token_b)
        for label in ("c", "d"):
            token = token_c if label == "c" else token_d
            with self.subTest(teacher=label):
                self.assert_detail_error(self.client.get(WEEK_PATH, token=token), 403)
                self.assert_detail_error(
                    self.client.post(
                        WEEK_PATH + "/save",
                        {
                            "request_id": new_id(),
                            "expected_version": 1,
                            "content": blank_content(),
                        },
                        token=token,
                    ),
                    403,
                )
                self.assert_detail_error(
                    self.client.post(
                        WEEK_PATH + "/confirm",
                        {"request_id": new_id(), "expected_version": 1},
                        token=token,
                    ),
                    403,
                )
                self.assert_detail_error(
                    self.client.get(
                        WEEK_PATH + "/operations/" + new_id(), token=token
                    ),
                    403,
                )
                self.assert_detail_error(
                    self.client.get(
                        WEEK_PATH + "/confirmations/" + new_id(), token=token
                    ),
                    403,
                )
        self.assertEqual(
            self.client.delete(SESSION_PATH, token=token_c).status_code, 204
        )
        self.assertEqual(
            self.client.delete(SESSION_PATH, token=token_d).status_code, 204
        )
        self.assertEqual(self.get_week(token_a).json()["version"], 1)

    def test_week_path_must_match_fixed_identity_context(self):
        token_a = self.login_token("a")
        token_c = self.login_token("c")
        bad_paths = [
            "/api/web/classes/sun-2/weekly/autumn-26/2026-12-21",
            "/api/web/classes/sun-1/weekly/spring-27/2026-12-21",
            "/api/web/classes/sun-1/weekly/autumn-26/2026-12-22",
            "/api/web/classes/sun-1/weekly/autumn-26/2026-12-20",
            "/api/web/classes/other/weekly/autumn-26/2026-12-21",
        ]
        for path in bad_paths:
            with self.subTest(path=path):
                self.assert_detail_error(
                    self.client.get(path, token=token_a), 404
                )
                self.assert_detail_error(
                    self.client.post(
                        path + "/save",
                        {
                            "request_id": new_id(),
                            "expected_version": 1,
                            "content": blank_content(),
                        },
                        token=token_a,
                    ),
                    404,
                )
                self.assert_detail_error(
                    self.client.get(path, token=token_c), 404
                )
                self.assert_detail_error(self.client.get(path), 401)

    def test_unknown_paths_and_methods_return_json_errors(self):
        token = self.login_token("a")
        self.assert_detail_error(
            self.client.post("/api/web/unknown", {"a": 1}, token=token), 404
        )
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/save", token=token), 405
        )
        self.assert_detail_error(
            self.client.post(WEEK_PATH, {}, token=token), 405
        )
        self.assert_detail_error(
            self.client.delete(WEEK_PATH, token=token), 405
        )
        self.assert_detail_error(
            self.client.get(SESSION_PATH, token=token), 405
        )
        self.assert_detail_error(
            self.client.post(SESSION_PATH + "/", {"teacher": "a"}), 404
        )
        malformed = self.client.post(
            WEEK_PATH + "/save", b"{not-json", token=token
        )
        self.assert_validation_error(malformed)
        wrong_ct = self.client.post(
            WEEK_PATH + "/save",
            b"not json",
            token=token,
            headers={"Content-Type": "text/plain"},
        )
        self.assert_validation_error(wrong_ct)

    def test_token_only_read_from_authorization_header(self):
        token = self.login_token("a")
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "?token=" + token), 401
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "?token=" + token, token="wrong-token"
            ),
            401,
        )
        response = self.client.post(
            WEEK_PATH + "/save",
            {
                "request_id": new_id(),
                "expected_version": 1,
                "content": blank_content(),
                "token": token,
            },
            token=token,
        )
        self.assert_validation_error(response)

    def test_access_checks_precede_body_validation(self):
        token_a = self.login_token("a")
        token_c = self.login_token("c")
        bad_body = {"request_id": "bad", "expected_version": "bad", "content": None}
        self.assert_detail_error(
            self.client.post(WEEK_PATH + "/save", bad_body, token=token_c),
            403,
        )
        self.assert_detail_error(
            self.client.post(
                WEEK_PATH + "/confirm", {"request_id": "bad"}, token=token_c
            ),
            403,
        )
        self.assert_detail_error(
            self.client.post(WEEK_PATH + "/save", bad_body), 401
        )
        bad_path = "/api/web/classes/sun-2/weekly/autumn-26/2026-12-21/save"
        self.assert_detail_error(
            self.client.post(bad_path, bad_body, token=token_a), 404
        )
