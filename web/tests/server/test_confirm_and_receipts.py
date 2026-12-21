from __future__ import annotations

from datetime import datetime
import unittest

from support import (
    SESSION_PATH,
    SESSION_TTL_SECONDS,
    WEEK_PATH,
    ASGIClient,
    FakeClock,
    ServerTestCase,
    blank_content,
    create_app,
    new_id,
)


class ConfirmationAndReceiptTests(ServerTestCase):
    def test_confirm_freezes_draft_snapshot_without_version_bump(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        initial = self.get_week(token_a).json()
        confirmed, request_id = self.confirm(
            token_a, 1, request_id=new_id()
        )
        snapshot = confirmed.json()
        self.assertEqual(
            set(snapshot),
            {
                "confirmation_id",
                "confirmation_version",
                "version",
                "confirmed_by",
                "confirmed_at",
                "content",
            },
        )
        self.assertEqual(snapshot["confirmation_version"], 1)
        self.assertEqual(snapshot["version"], 1)
        self.assertEqual(snapshot["confirmed_by"], "林老师")
        self.assertEqual(snapshot["content"], initial["content"])
        self.assertIsInstance(snapshot["confirmation_id"], str)
        confirmed_at = datetime.fromisoformat(snapshot["confirmed_at"])
        self.assertIsNotNone(confirmed_at.tzinfo)
        self.assertEqual(confirmed_at.utcoffset().total_seconds(), 0)
        week = self.get_week(token_b).json()
        self.assertEqual(week["version"], 1)
        self.assertEqual(week["content"], initial["content"])
        self.assertEqual(len(week["confirmations"]), 1)
        summary = week["confirmations"][0]
        self.assertEqual(
            set(summary),
            {
                "confirmation_id",
                "confirmation_version",
                "version",
                "confirmed_by",
                "confirmed_at",
            },
        )
        for key, value in summary.items():
            self.assertEqual(value, snapshot[key])
        by_b = self.client.get(
            WEEK_PATH + "/confirmations/" + snapshot["confirmation_id"],
            token=token_b,
        )
        self.assertEqual(by_b.status_code, 200, by_b.text())
        self.assertEqual(by_b.json(), snapshot)
        receipt = self.client.get(
            WEEK_PATH + "/operations/" + request_id, token=token_a
        )
        self.assertEqual(receipt.status_code, 200, receipt.text())
        self.assertEqual(
            receipt.json(), {"kind": "confirm", "result": snapshot}
        )

    def test_same_draft_version_does_not_duplicate_confirmation(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        first, request_id = self.confirm(token_a, 1)
        snapshot = first.json()
        replay, _ = self.confirm(
            token_a, 1, request_id=request_id
        )
        self.assertEqual(replay.json(), snapshot)
        self.clock.advance(30)
        by_b, b_request = self.confirm(token_b, 1)
        self.assertEqual(by_b.json(), snapshot)
        self.assertEqual(
            by_b.json()["confirmed_by"], snapshot["confirmed_by"]
        )
        week = self.get_week(token_a).json()
        self.assertEqual(week["version"], 1)
        self.assertEqual(len(week["confirmations"]), 1)
        b_receipt = self.client.get(
            WEEK_PATH + "/operations/" + b_request, token=token_b
        )
        self.assertEqual(b_receipt.status_code, 200, b_receipt.text())
        self.assertEqual(
            b_receipt.json(), {"kind": "confirm", "result": snapshot}
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/operations/" + b_request, token=token_a
            ),
            404,
        )
        stale, _ = self.confirm(token_b, 2, expect=409)
        self.assertIsInstance(stale.json()["detail"], str)
        self.assertEqual(
            len(self.get_week(token_a).json()["confirmations"]), 1
        )

    def test_edit_after_confirmation_keeps_old_snapshot_and_history(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        snapshot1 = self.confirm(token_a, 1)[0].json()
        self.clock.advance(60)
        content2 = blank_content()
        content2["days"][0]["morning_talk_topic"] = "第二版晨谈"
        save_response, save_id = self.save(token_b, content2, 1)
        self.assertEqual(save_response.json()["version"], 2)
        self.assertEqual(
            len(save_response.json()["confirmations"]), 1
        )
        self.assertEqual(
            save_response.json()["confirmations"][0]["confirmation_id"],
            snapshot1["confirmation_id"],
        )
        snapshot2_response, confirm_id2 = self.confirm(token_b, 2)
        snapshot2 = snapshot2_response.json()
        self.assertEqual(snapshot2["confirmation_version"], 2)
        self.assertEqual(snapshot2["version"], 2)
        self.assertEqual(snapshot2["confirmed_by"], "陈老师")
        self.assertEqual(snapshot2["content"], content2)
        self.assertNotEqual(
            snapshot2["confirmation_id"], snapshot1["confirmation_id"]
        )
        self.assertNotEqual(snapshot2["confirmed_at"], snapshot1["confirmed_at"])
        week = self.get_week(token_a).json()
        self.assertEqual(week["version"], 2)
        self.assertEqual(week["content"], content2)
        self.assertEqual(
            [item["confirmation_version"] for item in week["confirmations"]],
            [2, 1],
        )
        old = self.client.get(
            WEEK_PATH + "/confirmations/" + snapshot1["confirmation_id"],
            token=token_a,
        )
        self.assertEqual(old.status_code, 200, old.text())
        self.assertEqual(old.json(), snapshot1)
        new = self.client.get(
            WEEK_PATH + "/confirmations/" + snapshot2["confirmation_id"],
            token=token_b,
        )
        self.assertEqual(new.status_code, 200, new.text())
        self.assertEqual(new.json(), snapshot2)
        self.clock.advance(60)
        content3 = blank_content()
        content3["days"][4]["group_activity_theme"] = "第三版活动"
        saved3, _ = self.save(token_a, content3, 2)
        self.assertEqual(saved3.json()["version"], 3)
        week3 = self.get_week(token_a).json()
        self.assertEqual(week3["version"], 3)
        self.assertEqual(
            [item["confirmation_version"] for item in week3["confirmations"]],
            [2, 1],
        )
        for original, token in (
            (snapshot1, token_a),
            (snapshot2, token_b),
        ):
            reread = self.client.get(
                WEEK_PATH
                + "/confirmations/"
                + original["confirmation_id"],
                token=token,
            )
            self.assertEqual(reread.json(), original)
        stale, _ = self.confirm(token_b, 2, expect=409)
        self.assertIsInstance(stale.json()["detail"], str)
        snapshot3 = self.confirm(token_a, 3)[0].json()
        self.assertEqual(snapshot3["confirmation_version"], 3)
        self.assertEqual(snapshot3["version"], 3)
        self.assertEqual(snapshot3["confirmed_by"], "林老师")
        self.assertEqual(snapshot3["content"], content3)
        final = self.get_week(token_b).json()
        self.assertEqual(
            [item["confirmation_version"] for item in final["confirmations"]],
            [3, 2, 1],
        )
        self.assertEqual(len(final["confirmations"]), 3)
        self.assertEqual(
            self.client.get(
                WEEK_PATH + "/confirmations/" + snapshot1["confirmation_id"],
                token=token_b,
            ).json(),
            snapshot1,
        )
        self.assertEqual(
            self.client.get(
                WEEK_PATH + "/operations/" + save_id, token=token_b
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                WEEK_PATH + "/operations/" + confirm_id2, token=token_b
            ).json(),
            {"kind": "confirm", "result": snapshot2},
        )

    def test_confirm_rejects_bad_payloads(self):
        token = self.login_token("a")
        valid = {"request_id": new_id(), "expected_version": 1}
        cases = [
            ("extra-content", {**valid, "content": blank_content()}),
            ("extra-flag", {**valid, "flag": True}),
            ("missing-id", {"expected_version": 1}),
            ("missing-version", {"request_id": new_id()}),
            ("bad-id", {"request_id": "nope", "expected_version": 1}),
            ("null-id", {"request_id": None, "expected_version": 1}),
            ("str-version", {"request_id": new_id(), "expected_version": "1"}),
            ("float-version", {"request_id": new_id(), "expected_version": 1.0}),
            ("bool-version", {"request_id": new_id(), "expected_version": True}),
            ("negative-version", {"request_id": new_id(), "expected_version": -1}),
            ("list", [valid]),
        ]
        for label, body in cases:
            with self.subTest(case=label):
                response = self.client.post(
                    WEEK_PATH + "/confirm", body, token=token
                )
                self.assert_validation_error(response)
        week = self.get_week(token).json()
        self.assertEqual(week["version"], 1)
        self.assertEqual(week["confirmations"], [])

    def test_confirmation_lookup_scope_and_not_found(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        token_c = self.login_token("c")
        token_d = self.login_token("d")
        snapshot = self.confirm(token_a, 1)[0].json()
        confirmation_id = snapshot["confirmation_id"]
        for token in (token_a, token_b):
            response = self.client.get(
                WEEK_PATH + "/confirmations/" + confirmation_id,
                token=token,
            )
            self.assertEqual(response.status_code, 200, response.text())
            self.assertEqual(response.json(), snapshot)
        for token in (token_c, token_d):
            self.assert_detail_error(
                self.client.get(
                    WEEK_PATH + "/confirmations/" + confirmation_id,
                    token=token,
                ),
                403,
            )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/confirmations/" + confirmation_id
            ),
            401,
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/confirmations/" + new_id(), token=token_a
            ),
            404,
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/confirmations/not-a-uuid", token=token_a
            ),
            404,
        )
        self.assert_detail_error(
            self.client.get(
                "/api/web/classes/sun-1/weekly/autumn-26/2026-12-22/confirmations/"
                + confirmation_id,
                token=token_a,
            ),
            404,
        )
        self.assertEqual(
            self.client.get(
                WEEK_PATH + "/confirmations/" + confirmation_id.upper(),
                token=token_b,
            ).json(),
            snapshot,
        )

    def test_operation_receipts_only_for_original_operator_and_frozen(self):
        token_a = self.login_token("a")
        token_b = self.login_token("b")
        token_c = self.login_token("c")
        token_d = self.login_token("d")
        content_a = blank_content()
        content_a["days"][0]["morning_talk_topic"] = "甲稿"
        save_response, save_id = self.save(token_a, content_a, 1)
        frozen_week = save_response.json()
        confirm_response, confirm_id = self.confirm(token_a, 2)
        frozen_snapshot = confirm_response.json()
        content_b = blank_content()
        content_b["days"][1]["morning_talk_topic"] = "乙稿"
        saved_b, save_b_id = self.save(token_b, content_b, 2)
        self.assertEqual(saved_b.json()["version"], 3)
        for request_id, kind, result in (
            (save_id, "save", frozen_week),
            (confirm_id, "confirm", frozen_snapshot),
        ):
            with self.subTest(request_id=request_id):
                response = self.client.get(
                    WEEK_PATH + "/operations/" + request_id, token=token_a
                )
                self.assertEqual(response.status_code, 200, response.text())
                payload = response.json()
                self.assertEqual(set(payload), {"kind", "result"})
                self.assertEqual(payload["kind"], kind)
                self.assertEqual(payload["result"], result)
                self.assert_detail_error(
                    self.client.get(
                        WEEK_PATH + "/operations/" + request_id, token=token_b
                    ),
                    404,
                )
                for token in (token_c, token_d):
                    self.assert_detail_error(
                        self.client.get(
                            WEEK_PATH + "/operations/" + request_id,
                            token=token,
                        ),
                        403,
                    )
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/operations/" + save_b_id, token=token_a),
            404,
        )
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/operations/" + save_id), 401
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/operations/" + new_id(), token=token_a
            ),
            404,
        )
        self.assert_detail_error(
            self.client.get(
                WEEK_PATH + "/operations/not-a-uuid", token=token_a
            ),
            404,
        )

    def test_lost_save_response_lookup_and_same_id_retry(self):
        token = self.login_token("a")
        content = blank_content()
        content["days"][0]["morning_talk_topic"] = "断线重取"
        save_id = new_id()
        body = {
            "request_id": save_id,
            "expected_version": 1,
            "content": content,
        }
        lost = self.client.post(WEEK_PATH + "/save", body, token=token)
        self.assertEqual(lost.status_code, 200, lost.text())
        lookup = self.client.get(
            WEEK_PATH + "/operations/" + save_id, token=token
        )
        self.assertEqual(lookup.status_code, 200, lookup.text())
        recovered = lookup.json()
        self.assertEqual(recovered["kind"], "save")
        self.assertEqual(recovered["result"]["version"], 2)
        self.assertEqual(recovered["result"]["content"], content)
        retry = self.client.post(WEEK_PATH + "/save", body, token=token)
        self.assertEqual(retry.status_code, 200, retry.text())
        self.assertEqual(retry.json(), recovered["result"])
        self.assertEqual(self.get_week(token).json()["version"], 2)
        unknown_id = new_id()
        self.assert_detail_error(
            self.client.get(WEEK_PATH + "/operations/" + unknown_id, token=token),
            404,
        )
        retry_body = {
            "request_id": unknown_id,
            "expected_version": 2,
            "content": blank_content(),
        }
        first_success = self.client.post(
            WEEK_PATH + "/save", retry_body, token=token
        )
        self.assertEqual(first_success.status_code, 200, first_success.text())
        self.assertEqual(first_success.json()["version"], 3)
        again = self.client.post(WEEK_PATH + "/save", retry_body, token=token)
        self.assertEqual(again.json(), first_success.json())
        self.assertEqual(self.get_week(token).json()["version"], 3)

    def test_lost_confirm_response_lookup_and_same_id_retry(self):
        token = self.login_token("a")
        self.save(token, blank_content(), 1)
        confirm_id = new_id()
        body = {"request_id": confirm_id, "expected_version": 2}
        lost = self.client.post(WEEK_PATH + "/confirm", body, token=token)
        self.assertEqual(lost.status_code, 200, lost.text())
        lookup = self.client.get(
            WEEK_PATH + "/operations/" + confirm_id, token=token
        )
        self.assertEqual(lookup.status_code, 200, lookup.text())
        payload = lookup.json()
        self.assertEqual(payload["kind"], "confirm")
        snapshot = payload["result"]
        self.assertEqual(snapshot["confirmation_version"], 1)
        self.assertEqual(snapshot["version"], 2)
        self.assertEqual(snapshot["content"], blank_content())
        retry = self.client.post(WEEK_PATH + "/confirm", body, token=token)
        self.assertEqual(retry.json(), snapshot)
        week = self.get_week(token).json()
        self.assertEqual(week["version"], 2)
        self.assertEqual(len(week["confirmations"]), 1)
        no_duplicate = self.confirm(token, 2)[0].json()
        self.assertEqual(no_duplicate, snapshot)
        self.assertEqual(
            len(self.get_week(token).json()["confirmations"]), 1
        )

    def test_restart_clears_sessions_draft_confirmations_and_receipts(self):
        token = self.login_token("a")
        content = blank_content()
        content["days"][0]["morning_talk_topic"] = "重启前"
        saved, save_id = self.save(token, content, 1)
        self.assertEqual(saved.json()["version"], 2)
        snapshot = self.confirm(token, 2)[0].json()
        fresh_app = create_app(
            clock=self.clock, session_ttl_seconds=SESSION_TTL_SECONDS
        )
        fresh_client = ASGIClient(fresh_app)
        for path in (WEEK_PATH,):
            response = fresh_client.get(path, token=token)
            self.assertEqual(response.status_code, 401)
        self.assertEqual(
            fresh_client.delete(SESSION_PATH, token=token).status_code, 401
        )
        login = fresh_client.post(SESSION_PATH, {"teacher": "a"})
        self.assertEqual(login.status_code, 200, login.text())
        new_token = login.json()["token"]
        week = fresh_client.get(WEEK_PATH, token=new_token).json()
        self.assertEqual(week["version"], 1)
        self.assertEqual(week["confirmations"], [])
        self.assertEqual(week["content"]["days"][0]["morning_talk_topic"], "")
        self.assertNotEqual(week["content"], content)
        self.assert_detail_error(
            fresh_client.get(
                WEEK_PATH + "/confirmations/" + snapshot["confirmation_id"],
                token=new_token,
            ),
            404,
        )
        self.assert_detail_error(
            fresh_client.get(
                WEEK_PATH + "/operations/" + save_id, token=new_token
            ),
            404,
        )
        self.assertEqual(self.get_week(token).json()["version"], 2)
