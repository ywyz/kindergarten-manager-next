from __future__ import annotations

import unittest

from support import (
    CLASS_A1,
    CLASS_A2,
    CLASS_B1,
    GAME_KEYS,
    TEACHER_A,
    TEACHER_B,
    TEACHER_C,
    TEACHER_D,
    TERM_1,
    TERM_2,
    WEEK_1,
    WEEK_2,
    ServerTestCase,
    blank_content,
    new_id,
    week_path,
)


class WeeklyReadAndHistoryTests(ServerTestCase):
    def test_empty_week_and_upstream_content_normalization(self):
        tab = self.login_tab("join-a")
        empty = self.get_week(tab)
        self.assert_no_store_json(empty)
        payload = empty.json()
        self.assert_week_shape(payload)
        self.assertEqual(payload["version"], 0)
        self.assertEqual(payload["content"], blank_content(WEEK_1))
        self.assertEqual(payload["confirmations"], [])
        self.assertEqual(payload["class_name"], "中一班")
        self.assertEqual(payload["term_name"], "2026 学年第一学期")
        partial = {
            "days": [
                {
                    "date": "2026-12-23",
                    "morning_talk_topic": None,
                    "group_activity_theme": "中段活动",
                },
                {"date": "2026-12-21", "morning_talk_topic": "周一晨谈"},
            ],
            "games": {
                "collective_2": {"name": "雪地寻宝"},
                "focus_area": {"name": "美工区", "date": None},
            },
        }
        self.upstream.set_week(version=4, content=partial)
        normalized = self.get_week(tab).json()
        self.assert_week_shape(normalized)
        self.assertEqual(normalized["version"], 4)
        days = normalized["content"]["days"]
        self.assertEqual(days[0]["morning_talk_topic"], "周一晨谈")
        self.assertEqual(days[0]["group_activity_theme"], "")
        self.assertEqual(days[1]["morning_talk_topic"], "")
        self.assertEqual(days[2]["morning_talk_topic"], "")
        self.assertEqual(days[2]["group_activity_theme"], "中段活动")
        self.assertEqual(days[3]["morning_talk_topic"], "")
        self.assertEqual(days[4]["group_activity_theme"], "")
        games = normalized["content"]["games"]
        self.assertEqual(set(games), set(GAME_KEYS))
        self.assertIsNone(games["collective_1"])
        self.assertEqual(
            games["collective_2"], {"name": "雪地寻宝", "date": None}
        )
        self.assertIsNone(games["free_choice_1"])
        self.assertEqual(games["focus_area"], {"name": "美工区", "date": None})
        second = self.get_week(tab, path=week_path(week_start=WEEK_2)).json()
        self.assert_week_shape(second, week_start=WEEK_2)
        self.assertEqual(second["content"], blank_content(WEEK_2))
        self.assertEqual(second["version"], 0)

    def test_upstream_content_rejections(self):
        tab = self.login_tab("join-a")
        day = {
            "date": "2026-12-21",
            "morning_talk_topic": "",
            "group_activity_theme": "",
        }
        bad_contents = [
            {
                "days": [{**day, "date": "2026-12-26"}],
                "games": {},
            },
            {"days": [dict(day), dict(day)], "games": {}},
            {"days": [{**day, "extra": 1}], "games": {}},
            {"days": [], "games": {"extra": None}},
            {
                "days": [],
                "games": {
                    "collective_1": {"name": "游戏", "date": "2026-12-26"}
                },
            },
            {"days": [], "games": {"collective_1": {"name": " "}}},
            {"days": [], "games": {"collective_1": {"date": None}}},
            {
                "days": [
                    {
                        "date": "2026-12-21",
                        "morning_talk_topic": "x" * 2001,
                        "group_activity_theme": "",
                    }
                ],
                "games": {},
            },
            {"days": [dict(day) for _ in range(6)], "games": {}},
            {"days": [], "games": {}, "extra": 1},
            {"days": [{**day, "morning_talk_topic": 1}], "games": {}},
            {
                "days": [],
                "games": {"collective_1": {"name": "x" * 201}},
            },
            {"content": [], "games": {}},
        ]
        for content in bad_contents:
            with self.subTest(content=content):
                self.upstream.set_week(version=1, content=content)
                response = tab.get(week_path())
                self.assert_detail_error(response, 502)
                self.assertNotIn("UPSTREAM-INTERNAL-MARKER", response.text())
        self.upstream.set_week(version=1, content=blank_content(WEEK_1))

        def bad_identity(method, path, data):
            if (
                method == "GET"
                and isinstance(data, dict)
                and "confirmation" in data
                and "content" in data
            ):
                return {**data, "class_id": CLASS_A2}
            return data

        self.upstream.mutator = bad_identity
        mutated = tab.get(week_path())
        self.assert_detail_error(mutated, 502)
        self.upstream.mutator = None

    def test_week_access_bounds_and_csrf(self):
        tab = self.login_tab("join-a")
        self.assert_detail_error(tab.get(week_path(), csrf=None), 403)
        self.assert_detail_error(tab.get(week_path(), csrf="wrong"), 403)
        self.assert_detail_error(
            tab.get(week_path(), origin="https://evil.example"), 403
        )
        self.assertEqual(self.get_week(tab).status_code, 200)
        unknown_term = new_id()
        cases = [
            (week_path(class_id=CLASS_A2), 403),
            (week_path(class_id=CLASS_B1), 403),
            (week_path(class_id=unknown_term), 403),
            (week_path(term_id=unknown_term), 422),
            (week_path(term_id=TERM_2, week_start=WEEK_1), 422),
            (week_path(week_start="2026-12-22"), 422),
            (week_path(week_start="2026-08-24"), 422),
            (week_path(week_start="2027-02-01"), 422),
            (week_path(term_id=TERM_2, week_start="2027-02-15"), 422),
            (week_path(week_start="not-a-date"), 422),
            (week_path(class_id="not-uuid"), 422),
            (week_path(term_id="not-uuid"), 422),
        ]
        for path, expected in cases:
            with self.subTest(path=path):
                response = tab.get(path)
                self.assert_detail_error(response, expected)
        self.assert_detail_error(self.new_tab().get(week_path()), 401)
        boundary_weeks = [
            (TERM_1, "2026-08-31", "2026 学年第一学期"),
            (TERM_1, "2027-01-25", "2026 学年第一学期"),
            (TERM_2, "2027-03-01", "2026 学年第二学期"),
            (TERM_2, "2027-06-21", "2026 学年第二学期"),
        ]
        for term_id, week_start, term_name in boundary_weeks:
            with self.subTest(week_start=week_start):
                response = self.get_week(
                    tab,
                    path=week_path(term_id=term_id, week_start=week_start),
                )
                payload = response.json()
                self.assert_week_shape(
                    payload, term_id=term_id, week_start=week_start
                )
                self.assertEqual(payload["term_name"], term_name)
        tab_c = self.login_tab("join-c")
        tab_d = self.login_tab("join-d")
        self.assert_detail_error(tab_c.get(week_path()), 403)
        self.get_week(tab_c, path=week_path(class_id=CLASS_A2))
        self.assert_detail_error(tab_d.get(week_path()), 403)
        self.get_week(tab_d, path=week_path(class_id=CLASS_B1))

    def test_confirmations_history_seen_and_revalidation(self):
        tab_a = self.login_tab("join-a")
        tab_b = self.login_tab("join-b")
        content1 = blank_content(WEEK_1)
        content1["days"][0]["morning_talk_topic"] = "第一版晨谈"
        saved1, _ = self.save(tab_a, content1, 0)
        self.assertEqual(saved1.json()["version"], 1)
        self.assertEqual(saved1.json()["confirmations"], [])
        snapshot1_response, request1 = self.confirm(tab_a, 1)
        snapshot1 = snapshot1_response.json()
        self.assert_snapshot_shape(snapshot1)
        self.assertEqual(snapshot1["confirmation_version"], 1)
        self.assertEqual(snapshot1["version"], 1)
        self.assertEqual(snapshot1["confirmed_by"], "林老师")
        self.assertEqual(snapshot1["content"], content1)
        week_a = tab_a.get(week_path())
        self.assertNotIn(TEACHER_A, week_a.text())
        self.assertNotIn(TEACHER_B, week_a.text())
        week_a_json = week_a.json()
        self.assertEqual(
            [item["confirmation_version"] for item in week_a_json["confirmations"]],
            [1],
        )
        self.assertEqual(
            week_a_json["confirmations"][0]["confirmed_by"], "林老师"
        )
        week_b_json = self.get_week(tab_b).json()
        self.assertEqual(
            week_b_json["confirmations"][0]["confirmed_by"], "搭班老师"
        )
        self.assertEqual(
            week_b_json["confirmations"][0]["confirmation_id"],
            snapshot1["confirmation_id"],
        )
        self.clock.advance(30)
        content2 = blank_content(WEEK_1)
        content2["days"][1]["group_activity_theme"] = "第二版活动"
        saved2, _ = self.save(tab_b, content2, 1)
        self.assertEqual(saved2.json()["version"], 2)
        self.assertEqual(len(saved2.json()["confirmations"]), 1)
        snapshot2 = self.confirm(tab_b, 2)[0].json()
        self.assert_snapshot_shape(snapshot2)
        self.assertEqual(snapshot2["confirmation_version"], 2)
        self.assertEqual(snapshot2["confirmed_by"], "陈老师")
        self.assertEqual(snapshot2["content"], content2)
        latest_a = self.get_week(tab_a)
        self.assertNotIn(TEACHER_A, latest_a.text())
        self.assertNotIn(TEACHER_B, latest_a.text())
        view_a = {
            item["confirmation_version"]: item["confirmed_by"]
            for item in latest_a.json()["confirmations"]
        }
        self.assertEqual(view_a, {2: "搭班老师", 1: "林老师"})
        latest_b = self.get_week(tab_b).json()
        view_b = {
            item["confirmation_version"]: item["confirmed_by"]
            for item in latest_b["confirmations"]
        }
        self.assertEqual(view_b, {2: "陈老师", 1: "搭班老师"})
        self.assertEqual(
            [
                item["confirmation_id"]
                for item in latest_b["confirmations"]
            ],
            [snapshot2["confirmation_id"], snapshot1["confirmation_id"]],
        )
        conf_suffix = "/confirmations/" + snapshot1["confirmation_id"]
        before_lookup = len(
            self.upstream.calls_matching(
                "GET", "/confirmations/" + snapshot1["confirmation_id"]
            )
        )
        reread_a = tab_a.get(week_path(suffix=conf_suffix))
        self.assertEqual(reread_a.status_code, 200, reread_a.text())
        self.assertEqual(reread_a.json(), snapshot1)
        reread_b = tab_b.get(week_path(suffix=conf_suffix))
        self.assertEqual(reread_b.status_code, 200, reread_b.text())
        self.assert_snapshot_shape(reread_b.json())
        self.assertEqual(reread_b.json()["confirmed_by"], "搭班老师")
        self.assertEqual(reread_b.json()["content"], content1)
        after_lookup = len(
            self.upstream.calls_matching(
                "GET", "/confirmations/" + snapshot1["confirmation_id"]
            )
        )
        self.assertEqual(after_lookup, before_lookup + 2)
        self.clock.advance(30)
        content3 = blank_content(WEEK_1)
        content3["days"][4]["morning_talk_topic"] = "第三版"
        saved3, _ = self.save(tab_a, content3, 2)
        self.assertEqual(saved3.json()["version"], 3)
        snapshot3 = self.confirm(tab_a, 3)[0].json()
        self.assertEqual(snapshot3["confirmation_version"], 3)
        final_versions = [
            item["confirmation_version"]
            for item in self.get_week(tab_b).json()["confirmations"]
        ]
        self.assertEqual(final_versions, [3, 2, 1])
        for original in (snapshot1, snapshot2):
            reread = tab_b.get(
                week_path(
                    suffix="/confirmations/" + original["confirmation_id"]
                )
            ).json()
            self.assertEqual(
                reread["confirmation_id"], original["confirmation_id"]
            )
            self.assertEqual(reread["content"], original["content"])
        self.assertEqual(
            tab_a.get(
                week_path(
                    suffix="/confirmations/" + snapshot3["confirmation_id"]
                )
            ).json(),
            snapshot3,
        )
        def hide_membership(method, path, data):
            if method == "GET" and path.endswith("/me/class"):
                return None
            return data

        self.upstream.mutator = hide_membership
        blocked = tab_b.get(week_path(suffix=conf_suffix))
        self.assert_detail_error(blocked, 403)
        self.upstream.mutator = None
        self.assertEqual(
            tab_b.get(week_path(suffix=conf_suffix)).status_code, 200
        )

        def drop_content(method, path, data):
            if (
                method == "GET"
                and "/confirmations/" in path
                and isinstance(data, dict)
            ):
                data.pop("content", None)
            return data

        self.upstream.mutator = drop_content
        bad = tab_a.get(week_path(suffix=conf_suffix))
        self.assert_detail_error(bad, 502)
        self.upstream.mutator = None

        def null_confirmed_by(method, path, data):
            if (
                method == "GET"
                and "/confirmations/" in path
                and isinstance(data, dict)
            ):
                return {**data, "confirmed_by": None}
            return data

        self.upstream.mutator = null_confirmed_by
        null_view = tab_a.get(week_path(suffix=conf_suffix))
        self.assertEqual(null_view.status_code, 200, null_view.text())
        self.assertEqual(null_view.json()["confirmed_by"], "搭班老师")
        self.upstream.mutator = None
