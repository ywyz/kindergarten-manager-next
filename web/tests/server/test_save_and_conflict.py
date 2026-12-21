from __future__ import annotations

import copy
import unittest

from support import (
    GAME_KEYS,
    WEEK_DAYS,
    WEEK_PATH,
    ServerTestCase,
    blank_content,
    new_id,
)


class SaveAndConflictTests(ServerTestCase):
    def test_two_teachers_share_saved_week_and_version(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        content_a = blank_content()
        content_a["days"][0]["morning_talk_topic"] = "冬天的早晨"
        content_a["days"][1]["group_activity_theme"] = "我会戴手套"
        saved_a, _ = self.save(token_a, content_a, 1)
        week_a = saved_a.json()
        self.assertEqual(
            set(week_a),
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
        self.assertEqual(week_a["version"], 2)
        self.assertEqual(week_a["content"], content_a)
        self.assertEqual(week_a["confirmations"], [])
        week_b = self.get_week(token_b).json()
        self.assertEqual(week_b["version"], 2)
        self.assertEqual(week_b["content"], content_a)
        content_b = copy.deepcopy(content_a)
        content_b["days"][2]["group_activity_theme"] = "小雪花飘呀飘"
        content_b["games"]["collective_1"] = {
            "name": "滚雪球",
            "date": "2026-12-22",
        }
        content_b["games"]["collective_2"] = {
            "name": "雪地寻宝",
            "date": None,
        }
        content_b["games"]["focus_area"] = {
            "name": "美工区：小雪人",
            "date": "2026-12-25",
        }
        saved_b, _ = self.save(token_b, content_b, 2)
        self.assertEqual(saved_b.json()["version"], 3)
        self.assertEqual(saved_b.json()["content"], content_b)
        self.assertEqual(self.get_week(token_a).json()["content"], content_b)

    def test_save_replay_returns_frozen_original_result(self):
        token = self.login_token("a")
        content1 = blank_content()
        content1["days"][0]["morning_talk_topic"] = "第一版"
        first, request_id = self.save(
            token, content1, 1, request_id=new_id()
        )
        expected = first.json()
        self.assertEqual(expected["version"], 2)
        content2 = blank_content()
        content2["days"][0]["morning_talk_topic"] = "第二版"
        second, _ = self.save(token, content2, 2)
        self.assertEqual(second.json()["version"], 3)
        replay, _ = self.save(
            token, content1, 1, request_id=request_id
        )
        self.assertEqual(replay.json(), expected)
        current = self.get_week(token).json()
        self.assertEqual(current["version"], 3)
        self.assertEqual(current["content"], content2)
        operation = self.client.get(
            WEEK_PATH + "/operations/" + request_id, token=token
        )
        self.assertEqual(operation.status_code, 200, operation.text())
        self.assertEqual(operation.json(), {"kind": "save", "result": expected})
        again = self.get_week(token).json()
        self.assertEqual(again, current)

    def test_save_version_conflict_is_atomic_and_not_recorded(self):
        token = self.login_token("a")
        initial = self.get_week(token).json()
        failed_id = new_id()
        conflict, _ = self.save(
            token,
            blank_content(),
            2,
            request_id=failed_id,
            expect=409,
        )
        self.assertIsInstance(conflict.json()["detail"], str)
        self.assert_no_store_json(conflict)
        self.assertEqual(self.get_week(token).json(), initial)
        missing = self.client.get(
            WEEK_PATH + "/operations/" + failed_id, token=token
        )
        self.assert_detail_error(missing, 404)
        zero_conflict, _ = self.save(token, blank_content(), 0, expect=409)
        self.assertIsInstance(zero_conflict.json()["detail"], str)
        saved, _ = self.save(token, blank_content(), 1)
        self.assertEqual(saved.json()["version"], 2)
        stale, _ = self.save(token, blank_content(), 1, expect=409)
        self.assertIsInstance(stale.json()["detail"], str)
        self.assertEqual(self.get_week(token).json()["version"], 2)

    def test_reused_request_id_rejected_for_content_version_kind(self):
        token_a = self.login_token("a")
        content1 = blank_content()
        content1["days"][0]["morning_talk_topic"] = "甲稿"
        saved, request_id = self.save(token_a, content1, 1)
        self.assertEqual(saved.json()["version"], 2)
        different_content = copy.deepcopy(content1)
        different_content["days"][0]["morning_talk_topic"] = "换内容"
        r1, _ = self.save(
            token_a,
            different_content,
            1,
            request_id=request_id,
            expect=409,
        )
        self.assertIsInstance(r1.json()["detail"], str)
        r2, _ = self.save(
            token_a,
            content1,
            2,
            request_id=request_id,
            expect=409,
        )
        self.assertIsInstance(r2.json()["detail"], str)
        r3 = self.client.post(
            WEEK_PATH + "/confirm",
            {"request_id": request_id, "expected_version": 2},
            token=token_a,
        )
        self.assert_detail_error(r3, 409)
        week = self.get_week(token_a).json()
        self.assertEqual(week["version"], 2)
        self.assertEqual(week["content"], content1)
        self.assertEqual(week["confirmations"], [])

    def test_request_id_reuse_across_actors_is_rejected(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        saved, save_id = self.save(token_a, blank_content(), 1)
        self.assertEqual(saved.json()["version"], 2)
        for token, path, body in (
            (
                token_b,
                WEEK_PATH + "/save",
                {
                    "request_id": save_id,
                    "expected_version": 2,
                    "content": blank_content(),
                },
            ),
            (
                token_b,
                WEEK_PATH + "/confirm",
                {"request_id": save_id, "expected_version": 2},
            ),
        ):
            with self.subTest(path=path):
                self.assert_detail_error(
                    self.client.post(path, body, token=token), 409
                )
        confirmed, confirm_id = self.confirm(token_a, 2)
        self.assertEqual(confirmed.json()["confirmation_version"], 1)
        replay, _ = self.confirm(token_a, 2, request_id=confirm_id)
        self.assertEqual(replay.json(), confirmed.json())
        for token, path, body in (
            (
                token_b,
                WEEK_PATH + "/confirm",
                {"request_id": confirm_id, "expected_version": 2},
            ),
            (
                token_a,
                WEEK_PATH + "/confirm",
                {"request_id": confirm_id, "expected_version": 3},
            ),
            (
                token_b,
                WEEK_PATH + "/save",
                {
                    "request_id": confirm_id,
                    "expected_version": 2,
                    "content": blank_content(),
                },
            ),
        ):
            with self.subTest(path=path, body=body):
                self.assert_detail_error(
                    self.client.post(path, body, token=token), 409
                )
        week = self.get_week(token_a).json()
        self.assertEqual(week["version"], 2)
        self.assertEqual(len(week["confirmations"]), 1)

    def test_save_rejects_bad_top_level_payloads(self):
        token = self.login_token("a")
        valid = {
            "request_id": new_id(),
            "expected_version": 1,
            "content": blank_content(),
        }
        cases = [("extra", {**valid, "extra": 1})]
        for field in ("request_id", "expected_version", "content"):
            missing = dict(valid)
            del missing[field]
            cases.append((f"missing-{field}", missing))
        for value in ("not-a-uuid", "", 123, None, True):
            cases.append((f"id-{value!r}", {**valid, "request_id": value}))
        for value in ("1", 1.0, True, None, -1):
            cases.append((f"version-{value!r}", {**valid, "expected_version": value}))
        cases.extend(
            [
                ("content-null", {**valid, "content": None}),
                ("content-list", {**valid, "content": []}),
                ("body-list", [valid]),
                ("body-str", "text"),
            ]
        )
        for label, body in cases:
            with self.subTest(case=label):
                response = self.client.post(
                    WEEK_PATH + "/save", body, token=token
                )
                self.assert_validation_error(response)
        week = self.get_week(token).json()
        self.assertEqual(week["version"], 1)
        self.assertEqual(week["confirmations"], [])

    def test_save_rejects_invalid_days_structure_and_dates(self):
        token = self.login_token("a")

        def post(content):
            return self.client.post(
                WEEK_PATH + "/save",
                {
                    "request_id": new_id(),
                    "expected_version": 1,
                    "content": content,
                },
                token=token,
            )

        cases = []
        content = blank_content()
        content["extra"] = 1
        cases.append(("content-extra", content))
        content = blank_content()
        del content["days"]
        cases.append(("missing-days", content))
        content = blank_content()
        del content["games"]
        cases.append(("missing-games", content))
        content = blank_content()
        content["days"] = "x"
        cases.append(("days-not-list", content))
        content = blank_content()
        content["days"].pop()
        cases.append(("days-four", content))
        content = blank_content()
        content["days"].append(copy.deepcopy(content["days"][0]))
        cases.append(("days-six", content))
        content = blank_content()
        content["days"][0], content["days"][1] = content["days"][1], content["days"][0]
        cases.append(("days-reordered", content))
        bad_dates = [
            "2026-12-26",
            "2026-12-20",
            "2026-12-23T00:00:00",
            "2026-12-23 ",
            "2026-12-23/",
        ]
        for bad in bad_dates:
            content = blank_content()
            content["days"][2]["date"] = bad
            cases.append((f"date-{bad!r}", content))
        for label, content in cases:
            with self.subTest(case=label):
                self.assert_validation_error(post(content))
        self.assertEqual(self.get_week(token).json()["version"], 1)

    def test_save_rejects_invalid_day_fields_and_lengths(self):
        token = self.login_token("a")

        def post(content):
            return self.client.post(
                WEEK_PATH + "/save",
                {
                    "request_id": new_id(),
                    "expected_version": 1,
                    "content": content,
                },
                token=token,
            )

        cases = []
        content = blank_content()
        content["days"][0]["extra"] = "x"
        cases.append(("day-extra", content))
        for field in ("date", "morning_talk_topic", "group_activity_theme"):
            content = blank_content()
            del content["days"][1][field]
            cases.append((f"day-missing-{field}", content))
        for field in ("morning_talk_topic", "group_activity_theme"):
            for value in (None, 1, True, [], {}):
                content = blank_content()
                content["days"][2][field] = value
                cases.append((f"{field}-{type(value).__name__}", content))
            content = blank_content()
            content["days"][2][field] = "雪" * 2001
            cases.append((f"{field}-too-long", content))
        for label, content in cases:
            with self.subTest(case=label):
                self.assert_validation_error(post(content))
        self.assertEqual(self.get_week(token).json()["version"], 1)

    def test_save_rejects_invalid_games_and_game_fields(self):
        token = self.login_token("a")

        def post(content):
            return self.client.post(
                WEEK_PATH + "/save",
                {
                    "request_id": new_id(),
                    "expected_version": 1,
                    "content": content,
                },
                token=token,
            )

        cases = []
        content = blank_content()
        content["games"]["extra"] = None
        cases.append(("games-extra", content))
        for key in GAME_KEYS:
            content = blank_content()
            del content["games"][key]
            cases.append((f"game-missing-{key}", content))
        content = blank_content()
        content["games"] = None
        cases.append(("games-null", content))
        content = blank_content()
        content["games"]["collective_1"] = {"name": "雪", "date": None, "extra": 1}
        cases.append(("game-extra", content))
        content = blank_content()
        content["games"]["collective_1"] = {"name": "雪"}
        cases.append(("game-missing-date", content))
        content = blank_content()
        content["games"]["collective_1"] = {"date": None}
        cases.append(("game-missing-name", content))
        for bad_name in ("", "   ", 1, None, "雪" * 201, True):
            content = blank_content()
            content["games"]["collective_2"] = {"name": bad_name, "date": None}
            cases.append((f"name-{bad_name!r}", content))
        for bad_date in ("2026-12-26", "2026-12-22T00:00:00", "", 1, True):
            content = blank_content()
            content["games"]["free_choice_1"] = {"name": "游戏", "date": bad_date}
            cases.append((f"date-{bad_date!r}", content))
        for bad_value in (1, "x", []):
            content = blank_content()
            content["games"]["focus_area"] = bad_value
            cases.append((f"value-{bad_value!r}", content))
        for label, content in cases:
            with self.subTest(case=label):
                self.assert_validation_error(post(content))
        self.assertEqual(self.get_week(token).json()["version"], 1)

    def test_save_accepts_valid_edges_and_roundtrips_exactly(self):
        token = self.login_token("a")
        content = blank_content()
        content["days"][0]["morning_talk_topic"] = "雪" * 2000
        content["days"][1]["group_activity_theme"] = ""
        content["games"]["collective_1"] = {
            "name": "游" * 200,
            "date": "2026-12-21",
        }
        content["games"]["collective_2"] = {"name": "雪", "date": None}
        content["games"]["focus_area"] = {"name": "戏", "date": "2026-12-25"}
        upper_id = new_id().upper()
        saved, _ = self.save(
            token, content, 1, request_id=upper_id
        )
        week = saved.json()
        self.assertEqual(week["version"], 2)
        self.assertEqual(week["content"], content)
        operation = self.client.get(
            WEEK_PATH + "/operations/" + upper_id.lower(), token=token
        )
        self.assertEqual(operation.status_code, 200, operation.text())
        self.assertEqual(operation.json()["result"], week)
        replay, _ = self.save(
            token, content, 1, request_id=upper_id.lower()
        )
        self.assertEqual(replay.json(), week)
        cleared, _ = self.save(token, blank_content(), 2)
        self.assertEqual(cleared.json()["version"], 3)
        self.assertEqual(cleared.json()["content"], blank_content())
        self.assertEqual(self.get_week(token).json()["content"], blank_content())

    def test_responses_do_not_alias_server_state(self):
        token = self.login_token("a")
        saved, _ = self.save(token, blank_content(), 1)
        saved.json()["content"]["days"][0]["morning_talk_topic"] = "外部修改"
        first = self.get_week(token).json()
        first["content"]["days"][0]["morning_talk_topic"] = "再修改"
        first["confirmations"].append({"bad": True})
        second = self.get_week(token).json()
        self.assertEqual(second["content"]["days"][0]["morning_talk_topic"], "")
        self.assertEqual(second["confirmations"], [])
