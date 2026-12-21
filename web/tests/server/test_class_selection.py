from __future__ import annotations

import unittest

from support import (
    CLASS_A1,
    CLASS_A2,
    CLASS_B1,
    ORIGIN,
    TEACHER_A,
    TEACHER_U,
    TERM_1,
    TERM_2,
    WEEK_1,
    ServerTestCase,
    week_path,
)


class ClassSelectionTests(ServerTestCase):
    def test_unbound_context_and_class_selection_flow(self):
        tab = self.login_tab("join-u")
        before_calls = list(self.upstream.calls)
        self.assertEqual(len(before_calls), 4)
        self.assertEqual(
            [call[1] for call in before_calls],
            [
                "/api/collaboration/redeem",
                "/api/collaboration/me",
                "/api/collaboration/classes",
                "/api/collaboration/me/class",
            ],
        )
        payload = tab.get("/api/web/session", csrf=None).json()
        self.assert_context(payload)
        self.assertEqual(payload["teacher_id"], TEACHER_U)
        self.assertEqual(payload["name"], "赵老师")
        self.assertIsNone(payload["class_id"])
        self.assertIsNone(payload["class_name"])
        self.assertEqual(payload["terms"], [])
        self.assertEqual(
            [item["class_id"] for item in payload["classes"]],
            [CLASS_A1, CLASS_A2],
        )
        self.assert_detail_error(tab.get(week_path()), 403)
        self.assertEqual(
            self.upstream.calls_matching("GET", "/weekly/" + TERM_1 + "/" + WEEK_1),
            [],
        )
        before_put = len(self.upstream.calls_matching("PUT", "/me/class"))
        response = self.put_class(tab, CLASS_A1)
        self.assert_no_store_json(response)
        updated = response.json()
        self.assert_context(updated)
        self.assertEqual(updated["class_id"], CLASS_A1)
        self.assertEqual(updated["class_name"], "中一班")
        self.assertEqual(
            [term["term_id"] for term in updated["terms"]], [TERM_1, TERM_2]
        )
        self.assertEqual(updated["csrf"], tab.csrf)
        puts = self.upstream.calls_matching("PUT", "/me/class")
        self.assertEqual(len(puts), before_put + 1)
        self.assertEqual(puts[-1][3], {"class_id": CLASS_A1})
        tail_paths = [call[1] for call in self.upstream.calls[-4:]]
        self.assertEqual(
            tail_paths,
            [
                "/api/collaboration/me",
                "/api/collaboration/classes",
                "/api/collaboration/me/class",
                "/api/collaboration/me/class/promotion",
            ],
        )
        self.assertEqual(self.get_week(tab).json()["version"], 0)

    def test_class_selection_rejections_and_bound_teacher_rules(self):
        tab = self.login_tab("join-u")
        bad_bodies = [
            {},
            {"class_id": CLASS_A1, "extra": True},
            {"class_id": "not-a-uuid"},
            {"class_id": None},
            {"class_id": 1},
            [],
            b"{not-json",
        ]
        for body in bad_bodies:
            with self.subTest(body=body):
                response = tab.put("/api/web/me/class", body)
                self.assert_detail_error(response, 422)
        cross = tab.put("/api/web/me/class", {"class_id": CLASS_B1})
        self.assert_detail_error(cross, 403)
        responses = [
            tab.put("/api/web/me/class", {"class_id": CLASS_A1}, origin=None),
            tab.put(
                "/api/web/me/class",
                {"class_id": CLASS_A1},
                origin="https://evil.example",
            ),
            tab.put("/api/web/me/class", {"class_id": CLASS_A1}, csrf=None),
            tab.put(
                "/api/web/me/class",
                {"class_id": CLASS_A1},
                csrf="wrong-token",
            ),
        ]
        for response in responses:
            self.assert_detail_error(response, 403)
        self.assertEqual(
            self.upstream.calls_matching("PUT", "/me/class"), []
        )
        self.assertIsNone(
            tab.get("/api/web/session", csrf=None).json()["class_id"]
        )
        bound = self.put_class(tab, CLASS_A1)
        self.assertEqual(bound.json()["class_id"], CLASS_A1)
        put_count = len(self.upstream.calls_matching("PUT", "/me/class"))
        for target in (CLASS_A2, CLASS_A1):
            with self.subTest(target=target):
                again = tab.put("/api/web/me/class", {"class_id": target})
                self.assert_detail_error(again, 409)
        self.assertEqual(
            len(self.upstream.calls_matching("PUT", "/me/class")), put_count
        )
        self.assertEqual(
            tab.get("/api/web/session", csrf=None).json()["class_id"], CLASS_A1
        )
        teacher_a = self.login_tab("join-a")
        change = teacher_a.put("/api/web/me/class", {"class_id": CLASS_A2})
        self.assert_detail_error(change, 409)
        self.assertEqual(
            len(self.upstream.calls_matching("PUT", "/me/class")), put_count
        )

    def test_context_reflects_current_upstream_names(self):
        tab = self.login_tab("join-a")
        self.upstream.rename_class(CLASS_A1, "中一班（新）")
        payload = tab.get("/api/web/session", csrf=None).json()
        self.assertEqual(payload["class_name"], "中一班（新）")
        classes = {
            item["class_id"]: item["display_name"]
            for item in payload["classes"]
        }
        self.assertEqual(classes[CLASS_A1], "中一班（新）")
        week = self.get_week(tab).json()
        self.assertEqual(week["class_name"], "中一班（新）")
