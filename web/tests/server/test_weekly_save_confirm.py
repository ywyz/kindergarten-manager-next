from __future__ import annotations

import copy
import unittest

from support import (
    CLASS_A1,
    CLASS_A2,
    CLASS_B1,
    FIXTURE_DIST,
    HOST,
    ORIGIN,
    SESSION_TTL_SECONDS,
    TEACHER_A,
    TEACHER_B,
    TEACHER_C,
    TEACHER_D,
    TERM_1,
    WEEK_1,
    ServerTestCase,
    Tab,
    blank_content,
    create_app,
    new_id,
    week_path,
)


class WeeklySaveConfirmTests(ServerTestCase):
    def test_save_forwards_exact_fields_and_maps_result(self):
        tab = self.login_tab("join-a")
        content = blank_content(WEEK_1)
        content["days"][0]["morning_talk_topic"] = "冬天的早晨"
        content["days"][2]["group_activity_theme"] = "小雪花"
        content["games"]["collective_1"] = {
            "name": "滚雪球",
            "date": "2026-12-22",
        }
        content["games"]["focus_area"] = {"name": "美工区", "date": None}
        request_id = new_id()
        saved, returned_id = self.save(
            tab,
            content,
            0,
            request_id=request_id,
        )
        self.assertEqual(returned_id, request_id)
        self.assert_no_store_json(saved)
        payload = saved.json()
        self.assert_week_shape(payload)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["content"], content)
        self.assertEqual(payload["confirmations"], [])
        calls = self.upstream.calls_matching("POST", "/save")
        self.assertEqual(len(calls), 1)
        _, path, bearer, upstream_body = calls[0]
        self.assertNotIn(request_id, path)
        self.assertTrue(bearer)
        self.assertEqual(
            upstream_body,
            {
                "request_id": request_id,
                "expected_version": 0,
                "content": content,
            },
        )
        self.assertEqual(
            set(upstream_body),
            {"request_id", "expected_version", "content"},
        )

    def test_save_validation_rejects_bad_bodies(self):
        tab = self.login_tab("join-a")
        request_id = new_id()
        base = blank_content(WEEK_1)

        def changed(change):
            value = copy.deepcopy(base)
            change(value)
            return value

        bad_contents = {
            "content-extra": changed(lambda c: c.__setitem__("extra", 1)),
            "day-extra": changed(
                lambda c: c["days"][0].__setitem__("extra", 1)
            ),
            "day-null": changed(
                lambda c: c["days"][0].__setitem__(
                    "morning_talk_topic", None
                )
            ),
            "day-long": changed(
                lambda c: c["days"][0].__setitem__(
                    "morning_talk_topic", "x" * 2001
                )
            ),
            "day-order": changed(lambda c: c["days"].reverse()),
            "day-four": changed(
                lambda c: c.__setitem__("days", c["days"][:4])
            ),
            "games-missing": changed(
                lambda c: c["games"].pop("focus_area")
            ),
            "games-extra": changed(
                lambda c: c["games"].__setitem__("extra", None)
            ),
            "slot-extra": changed(
                lambda c: c["games"].__setitem__(
                    "collective_1",
                    {"name": "游戏", "date": None, "extra": 1},
                )
            ),
            "slot-no-date": changed(
                lambda c: c["games"].__setitem__(
                    "collective_1", {"name": "游戏"}
                )
            ),
            "slot-blank": changed(
                lambda c: c["games"].__setitem__(
                    "collective_1", {"name": " ", "date": None}
                )
            ),
            "slot-long": changed(
                lambda c: c["games"].__setitem__(
                    "collective_1", {"name": "x" * 201, "date": None}
                )
            ),
            "slot-date-out": changed(
                lambda c: c["games"].__setitem__(
                    "collective_1",
                    {"name": "游戏", "date": "2026-12-26"},
                )
            ),
            "slot-date-bad": changed(
                lambda c: c["games"].__setitem__(
                    "collective_1", {"name": "游戏", "date": "bad"}
                )
            ),
        }
        bad_bodies = {
            "extra": {
                "request_id": request_id,
                "expected_version": 0,
                "content": base,
                "extra": True,
            },
            "missing-id": {"expected_version": 0, "content": base},
            "missing-version": {"request_id": request_id, "content": base},
            "missing-content": {
                "request_id": request_id,
                "expected_version": 0,
            },
            "bad-id": {
                "request_id": "bad",
                "expected_version": 0,
                "content": base,
            },
            "null-id": {
                "request_id": None,
                "expected_version": 0,
                "content": base,
            },
            "string-version": {
                "request_id": request_id,
                "expected_version": "0",
                "content": base,
            },
            "float-version": {
                "request_id": request_id,
                "expected_version": 0.0,
                "content": base,
            },
            "bool-version": {
                "request_id": request_id,
                "expected_version": True,
                "content": base,
            },
            "negative-version": {
                "request_id": request_id,
                "expected_version": -1,
                "content": base,
            },
            "list-body": [],
            "malformed": b"{bad",
            "duplicate-keys": b'{"x":1,"x":2}',
            "empty": b"",
        }
        for label, content in bad_contents.items():
            bad_bodies[label] = {
                "request_id": request_id,
                "expected_version": 0,
                "content": content,
            }
        for label, body in bad_bodies.items():
            with self.subTest(label=label):
                response = tab.post(week_path(suffix="/save"), body)
                self.assert_detail_error(response, 422)
        self.assertEqual(
            self.upstream.calls_matching("POST", "/save"), []
        )
        saved, _ = self.save(tab, base, 0)
        self.assertEqual(saved.json()["version"], 1)

    def test_confirm_validation_access_and_origin_csrf(self):
        tab = self.login_tab("join-a")
        request_id = new_id()
        bad_bodies = {
            "extra-content": {
                "request_id": request_id,
                "expected_version": 1,
                "content": {},
            },
            "extra-field": {
                "request_id": request_id,
                "expected_version": 1,
                "extra": True,
            },
            "missing-id": {"expected_version": 1},
            "missing-version": {"request_id": request_id},
            "bad-id": {"request_id": "bad", "expected_version": 1},
            "null-id": {"request_id": None, "expected_version": 1},
            "string-version": {
                "request_id": request_id,
                "expected_version": "1",
            },
            "float-version": {
                "request_id": request_id,
                "expected_version": 1.0,
            },
            "bool-version": {
                "request_id": request_id,
                "expected_version": True,
            },
            "negative-version": {
                "request_id": request_id,
                "expected_version": -1,
            },
            "list-body": [],
            "malformed": b"{bad",
            "duplicate-keys": b'{"x":1,"x":2}',
        }
        for label, body in bad_bodies.items():
            with self.subTest(label=label):
                response = tab.post(week_path(suffix="/confirm"), body)
                self.assert_detail_error(response, 422)
        self.assertEqual(
            self.upstream.calls_matching("POST", "/confirm"), []
        )
        unsaved = tab.post(
            week_path(suffix="/confirm"),
            {"request_id": new_id(), "expected_version": 0},
        )
        self.assert_detail_error(unsaved, 409)
        self.assertEqual(
            self.upstream.calls_matching("POST", "/confirm"), []
        )
        stale = tab.post(
            week_path(suffix="/confirm"),
            {"request_id": new_id(), "expected_version": 1},
        )
        self.assert_detail_error(stale, 409)
        self.assertEqual(
            len(self.upstream.calls_matching("POST", "/confirm")), 1
        )
        valid_body = {"request_id": new_id(), "expected_version": 1}
        for kwargs in [
            {"origin": None},
            {"origin": "https://evil.example"},
            {"csrf": None},
            {"csrf": "wrong"},
        ]:
            with self.subTest(kwargs=kwargs):
                response = tab.post(
                    week_path(suffix="/confirm"), valid_body, **kwargs
                )
                self.assert_detail_error(response, 403)
        self.assertEqual(
            len(self.upstream.calls_matching("POST", "/confirm")), 1
        )
        tab_c = self.login_tab("join-c")
        tab_d = self.login_tab("join-d")
        self.assert_detail_error(
            tab_c.post(week_path(suffix="/save"), {"bad": 1}), 403
        )
        self.assert_detail_error(
            tab_c.post(week_path(suffix="/confirm"), {"bad": 1}), 403
        )
        self.assert_detail_error(
            tab_d.post(week_path(suffix="/confirm"), {"bad": 1}), 403
        )
        self.assert_detail_error(
            self.new_tab().post(week_path(suffix="/save"), {"bad": 1}), 401
        )
        self.assertEqual(self.upstream.calls_matching("POST", "/save"), [])
        self.assertEqual(
            len(self.upstream.calls_matching("POST", "/confirm")), 1
        )
        self.assertEqual(tab.get(week_path()).json()["version"], 0)

    def test_conflicts_replay_and_operation_receipts(self):
        tab_a = self.login_tab("join-a")
        tab_b = self.login_tab("join-b")
        content_a = blank_content(WEEK_1)
        content_a["days"][0]["morning_talk_topic"] = "甲稿"
        content_b = blank_content(WEEK_1)
        content_b["days"][0]["morning_talk_topic"] = "乙稿"
        save_a_response, save_a_id = self.save(tab_a, content_a, 0)
        frozen_save = save_a_response.json()
        self.assertEqual(frozen_save["version"], 1)
        stale, _ = self.save(tab_b, content_b, 0, expect=409)
        self.assert_detail_error(stale, 409)
        self.assertNotIn("UPSTREAM-INTERNAL-MARKER", stale.text())
        current = self.get_week(tab_b).json()
        self.assertEqual(current["version"], 1)
        self.assertEqual(current["content"], content_a)
        replay, _ = self.save(
            tab_a, content_a, 0, request_id=save_a_id
        )
        self.assertEqual(replay.json(), frozen_save)
        self.assertEqual(self.get_week(tab_a).json()["version"], 1)
        changed, _ = self.save(
            tab_a, content_b, 0, request_id=save_a_id, expect=409
        )
        self.assert_detail_error(changed, 409)
        cross_kind = tab_a.post(
            week_path(suffix="/confirm"),
            {"request_id": save_a_id, "expected_version": 1},
        )
        self.assert_detail_error(cross_kind, 409)
        receipt = tab_a.get(week_path(suffix="/operations/" + save_a_id))
        self.assertEqual(receipt.status_code, 200, receipt.text())
        receipt_body = receipt.json()
        self.assertEqual(set(receipt_body), {"kind", "result"})
        self.assertEqual(receipt_body["kind"], "save")
        self.assertEqual(receipt_body["result"], frozen_save)
        self.assert_week_shape(receipt_body["result"])
        self.assert_no_store_json(receipt)
        snapshot1_response, confirm1_id = self.confirm(tab_a, 1)
        snapshot1 = snapshot1_response.json()
        self.assert_snapshot_shape(snapshot1)
        self.assertEqual(snapshot1["confirmation_version"], 1)
        self.assertEqual(snapshot1["confirmed_by"], "林老师")
        self.assertEqual(snapshot1["content"], content_a)
        confirm_calls = self.upstream.calls_matching("POST", "/confirm")
        self.assertEqual(
            confirm_calls[-1][3],
            {"request_id": confirm1_id, "expected_version": 1},
        )
        replay_confirm, _ = self.confirm(
            tab_a, 1, request_id=confirm1_id
        )
        self.assertEqual(replay_confirm.json(), snapshot1)
        b_response, b_confirm_id = self.confirm(tab_b, 1)
        b_snapshot = b_response.json()
        self.assert_snapshot_shape(b_snapshot)
        self.assertEqual(
            b_snapshot["confirmation_id"], snapshot1["confirmation_id"]
        )
        self.assertEqual(b_snapshot["confirmation_version"], 1)
        self.assertEqual(b_snapshot["confirmed_at"], snapshot1["confirmed_at"])
        self.assertEqual(b_snapshot["content"], content_a)
        self.assertEqual(b_snapshot["confirmed_by"], "搭班老师")
        week_now = self.get_week(tab_a).json()
        self.assertEqual(len(week_now["confirmations"]), 1)
        self.assertEqual(
            week_now["confirmations"][0]["confirmation_id"],
            snapshot1["confirmation_id"],
        )
        self.assertEqual(
            week_now["confirmations"][0]["confirmed_by"], "林老师"
        )
        stale_confirm, _ = self.confirm(tab_b, 2, expect=409)
        self.assert_detail_error(stale_confirm, 409)
        confirm_receipt = tab_a.get(
            week_path(suffix="/operations/" + confirm1_id)
        )
        self.assertEqual(confirm_receipt.status_code, 200, confirm_receipt.text())
        self.assertEqual(
            confirm_receipt.json(), {"kind": "confirm", "result": snapshot1}
        )
        b_receipt = tab_b.get(
            week_path(suffix="/operations/" + b_confirm_id)
        )
        self.assertEqual(b_receipt.status_code, 200, b_receipt.text())
        b_body = b_receipt.json()
        self.assertEqual(b_body["kind"], "confirm")
        self.assert_snapshot_shape(b_body["result"])
        self.assertEqual(
            b_body["result"]["confirmation_id"],
            snapshot1["confirmation_id"],
        )
        self.assertEqual(b_body["result"]["confirmed_by"], "搭班老师")
        self.assertEqual(b_body["result"]["content"], content_a)
        for request_id, viewer in [
            (save_a_id, tab_b),
            (confirm1_id, tab_b),
            (b_confirm_id, tab_a),
        ]:
            with self.subTest(request_id=request_id):
                response = viewer.get(
                    week_path(suffix="/operations/" + request_id)
                )
                self.assert_detail_error(response, 404)
        tab_c = self.login_tab("join-c")
        tab_d = self.login_tab("join-d")
        for viewer in (tab_c, tab_d):
            self.assert_detail_error(
                viewer.get(week_path(suffix="/operations/" + save_a_id)),
                403,
            )
        self.assert_detail_error(
            tab_a.get(week_path(suffix="/operations/" + new_id())), 404
        )
        self.assert_detail_error(
            tab_a.get(week_path(suffix="/operations/not-a-uuid")), 422
        )

    def test_lost_responses_recover_by_original_request_without_retry(self):
        tab = self.login_tab("join-a")
        content = blank_content(WEEK_1)
        content["days"][2]["morning_talk_topic"] = "断线找回"
        request_id = new_id()
        self.upstream.lose_next_save_response = True
        lost, _ = self.save(
            tab, content, 0, request_id=request_id, expect=504
        )
        self.assert_detail_error(lost, 504)
        self.assertEqual(
            len(self.upstream.calls_matching("POST", "/save")), 1
        )
        self.assertEqual(self.get_week(tab).json()["version"], 1)
        lookup = tab.get(week_path(suffix="/operations/" + request_id))
        self.assertEqual(lookup.status_code, 200, lookup.text())
        recovered = lookup.json()
        self.assertEqual(set(recovered), {"kind", "result"})
        self.assertEqual(recovered["kind"], "save")
        self.assert_week_shape(recovered["result"])
        self.assertEqual(recovered["result"]["version"], 1)
        self.assertEqual(recovered["result"]["content"], content)
        retry, _ = self.save(tab, content, 0, request_id=request_id)
        self.assertEqual(retry.json(), recovered["result"])
        self.assertEqual(
            len(self.upstream.calls_matching("POST", "/save")), 2
        )
        self.assertEqual(self.get_week(tab).json()["version"], 1)
        confirm_id = new_id()
        self.upstream.lose_next_confirm_response = True
        lost_confirm, _ = self.confirm(
            tab, 1, request_id=confirm_id, expect=504
        )
        self.assert_detail_error(lost_confirm, 504)
        self.assertEqual(
            len(self.upstream.calls_matching("POST", "/confirm")), 1
        )
        lookup_confirm = tab.get(
            week_path(suffix="/operations/" + confirm_id)
        )
        self.assertEqual(lookup_confirm.status_code, 200, lookup_confirm.text())
        confirm_payload = lookup_confirm.json()
        self.assertEqual(confirm_payload["kind"], "confirm")
        snapshot = confirm_payload["result"]
        self.assert_snapshot_shape(snapshot)
        self.assertEqual(snapshot["confirmation_version"], 1)
        self.assertEqual(snapshot["version"], 1)
        self.assertEqual(snapshot["content"], content)
        retry_confirm, _ = self.confirm(tab, 1, request_id=confirm_id)
        self.assertEqual(retry_confirm.json(), snapshot)
        self.assertEqual(
            len(self.upstream.calls_matching("POST", "/confirm")), 2
        )
        week = self.get_week(tab).json()
        self.assertEqual(len(week["confirmations"]), 1)
        self.assertEqual(
            week["confirmations"][0]["confirmation_id"],
            snapshot["confirmation_id"],
        )

    def test_restart_only_exposes_seen_latest_history(self):
        tab = self.login_tab("join-a")
        content1 = blank_content(WEEK_1)
        content1["days"][0]["morning_talk_topic"] = "版本一"
        self.save(tab, content1, 0)
        snap1 = self.confirm(tab, 1)[0].json()
        self.assertEqual(snap1["confirmed_by"], "林老师")
        self.clock.advance(10)
        content2 = blank_content(WEEK_1)
        content2["days"][0]["morning_talk_topic"] = "版本二"
        self.save(tab, content2, 1)
        snap2 = self.confirm(tab, 2)[0].json()
        self.assertEqual(snap2["confirmation_version"], 2)
        self.assertEqual(
            [
                item["confirmation_version"]
                for item in tab.get(week_path()).json()["confirmations"]
            ],
            [2, 1],
        )
        app2 = create_app(
            clock=self.clock,
            session_ttl_seconds=SESSION_TTL_SECONDS,
            transport=self.upstream,
            frontend_dir=FIXTURE_DIST,
            allowed_origin=ORIGIN,
        )
        tab2 = Tab(app2, origin=ORIGIN, host=HOST)
        login2 = tab2.post("/api/web/session", {"code": "recovery-a"})
        self.assertEqual(login2.status_code, 200, login2.text())
        self.assert_context(login2.json())
        fresh_week = tab2.get(week_path()).json()
        self.assertEqual(fresh_week["version"], 2)
        self.assertEqual(
            [item["confirmation_version"] for item in fresh_week["confirmations"]],
            [2],
        )
        old_read = tab2.get(
            week_path(suffix="/confirmations/" + snap1["confirmation_id"])
        )
        self.assertEqual(old_read.status_code, 200, old_read.text())
        self.assert_snapshot_shape(old_read.json())
        self.assertEqual(old_read.json()["confirmed_by"], "林老师")
        after = tab2.get(week_path()).json()
        self.assertEqual(
            [item["confirmation_version"] for item in after["confirmations"]],
            [2, 1],
        )
        self.assertEqual(
            [
                item["confirmation_version"]
                for item in tab.get(week_path()).json()["confirmations"]
            ],
            [2, 1],
        )

    def test_upstream_extra_fields_are_not_passed_through(self):
        tab = self.login_tab("join-a")

        def add_extras(method, path, data):
            if isinstance(data, dict):
                return {**data, "extra_field": "LEAK"}
            return data

        self.upstream.mutator = add_extras
        saved, _ = self.save(tab, blank_content(WEEK_1), 0)
        self.assertNotIn("LEAK", saved.text())
        self.assertNotIn("extra_field", saved.text())
        saved_payload = saved.json()
        self.assert_week_shape(saved_payload)
        self.assertNotIn("confirmation", saved_payload)
        confirmed, _ = self.confirm(tab, 1)
        self.assertNotIn("LEAK", confirmed.text())
        self.assertNotIn("extra_field", confirmed.text())
        snapshot = confirmed.json()
        self.assert_snapshot_shape(snapshot)
        for field in (
            "class_id",
            "grade",
            "term_name",
            "request_id",
            "replayed",
            "extra_field",
        ):
            self.assertNotIn(field, snapshot)
