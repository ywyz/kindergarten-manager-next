from __future__ import annotations

import asyncio
import threading
import unittest

from support import (
    SESSION_PATH,
    SESSION_TTL_SECONDS,
    WEEK_PATH,
    ASGIClient,
    FakeClock,
    NetworkGuard,
    blank_content,
    create_app,
    new_id,
)


class TrueConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.app = create_app(
            clock=self.clock,
            session_ttl_seconds=SESSION_TTL_SECONDS,
        )
        self.client = ASGIClient(self.app)
        self.worker_loops = [asyncio.new_event_loop() for _ in range(2)]
        for loop in self.worker_loops:
            loop.run_until_complete(asyncio.sleep(0))
        self.guard = NetworkGuard()
        self.guard.start()
        self.addCleanup(self._close_loops)
        self.addCleanup(self.guard.stop)

    def _close_loops(self) -> None:
        for loop in self.worker_loops:
            if not loop.is_closed():
                loop.close()

    def login(self, teacher: str) -> str:
        response = self.client.post(SESSION_PATH, {"teacher": teacher})
        self.assertEqual(response.status_code, 200, response.text())
        return response.json()["token"]

    def run_concurrently(
        self, calls: list[tuple[int, str, str, dict]]
    ) -> list:
        barrier = threading.Barrier(len(calls))
        results: list = [None] * len(calls)
        failures: list[BaseException] = []

        def worker(index: int, loop_index: int, method: str, path: str, kwargs: dict) -> None:
            try:
                barrier.wait(timeout=10)
                client = ASGIClient(self.app)
                results[index] = self.worker_loops[loop_index].run_until_complete(
                    client.request_async(method, path, **kwargs)
                )
            except BaseException as exc:
                failures.append(exc)

        threads = [
            threading.Thread(
                target=worker,
                args=(index, *call),
            )
            for index, call in enumerate(calls)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        if failures:
            raise failures[0]
        return results

    def assert_failure_receipt_absent(self, request_id: str, token: str) -> None:
        response = self.client.get(
            WEEK_PATH + "/operations/" + request_id, token=token
        )
        self.assertEqual(response.status_code, 404, response.text())

    def test_concurrent_conflicting_saves_accept_exactly_one(self):
        token_a = self.login("a")
        token_b = self.login("b")
        for round_index in range(5):
            current = self.client.get(WEEK_PATH, token=token_a).json()
            version = current["version"]
            content_a = blank_content()
            content_a["days"][0]["morning_talk_topic"] = f"甲-{round_index}"
            content_b = blank_content()
            content_b["days"][1]["group_activity_theme"] = f"乙-{round_index}"
            id_a, id_b = new_id(), new_id()
            body_a = {
                "request_id": id_a,
                "expected_version": version,
                "content": content_a,
            }
            body_b = {
                "request_id": id_b,
                "expected_version": version,
                "content": content_b,
            }
            responses = self.run_concurrently(
                [
                    (0, "POST", WEEK_PATH + "/save", {"body": body_a, "token": token_a}),
                    (1, "POST", WEEK_PATH + "/save", {"body": body_b, "token": token_b}),
                ]
            )
            with self.subTest(round=round_index):
                statuses = sorted(response.status_code for response in responses)
                self.assertEqual(statuses, [200, 409])
                if responses[0].status_code == 200:
                    winner, loser = responses[0], responses[1]
                    winning_id, winning_content = id_a, content_a
                    winner_token = token_a
                    losing_id, losing_token = id_b, token_b
                else:
                    winner, loser = responses[1], responses[0]
                    winning_id, winning_content = id_b, content_b
                    winner_token = token_b
                    losing_id, losing_token = id_a, token_a
                self.assertIsInstance(loser.json()["detail"], str)
                self.assertEqual(winner.json()["version"], version + 1)
                self.assertEqual(winner.json()["content"], winning_content)
                latest = self.client.get(WEEK_PATH, token=token_b).json()
                self.assertEqual(latest["version"], version + 1)
                self.assertEqual(latest["content"], winning_content)
                receipt = self.client.get(
                    WEEK_PATH + "/operations/" + winning_id,
                    token=winner_token,
                )
                self.assertEqual(receipt.status_code, 200)
                self.assertEqual(receipt.json()["result"], winner.json())
                self.assert_failure_receipt_absent(losing_id, losing_token)

    def test_concurrent_identical_request_replay_saves_once(self):
        token = self.login("a")
        for round_index in range(3):
            current = self.client.get(WEEK_PATH, token=token).json()
            version = current["version"]
            content = blank_content()
            content["days"][0]["morning_talk_topic"] = f"重放-{round_index}"
            request_id = new_id()
            body = {
                "request_id": request_id,
                "expected_version": version,
                "content": content,
            }
            responses = self.run_concurrently(
                [
                    (0, "POST", WEEK_PATH + "/save", {"body": body, "token": token}),
                    (1, "POST", WEEK_PATH + "/save", {"body": body, "token": token}),
                ]
            )
            with self.subTest(round=round_index):
                self.assertEqual(
                    [response.status_code for response in responses], [200, 200]
                )
                self.assertEqual(responses[0].json(), responses[1].json())
                self.assertEqual(responses[0].json()["version"], version + 1)
                self.assertEqual(responses[0].json()["content"], content)
                latest = self.client.get(WEEK_PATH, token=token).json()
                self.assertEqual(latest["version"], version + 1)
                self.assertEqual(latest["content"], content)
                receipt = self.client.get(
                    WEEK_PATH + "/operations/" + request_id, token=token
                )
                self.assertEqual(receipt.json()["result"], responses[0].json())

    def test_concurrent_confirms_same_draft_create_one_snapshot(self):
        token_a = self.login("a")
        token_b = self.login("b")
        for round_index in range(3):
            current = self.client.get(WEEK_PATH, token=token_a).json()
            version = current["version"]
            if round_index > 0:
                saved = self.client.post(
                    WEEK_PATH + "/save",
                    {
                        "request_id": new_id(),
                        "expected_version": version,
                        "content": blank_content(),
                    },
                    token=token_a,
                )
                self.assertEqual(saved.status_code, 200, saved.text())
                version = saved.json()["version"]
            id_a, id_b = new_id(), new_id()
            responses = self.run_concurrently(
                [
                    (
                        0,
                        "POST",
                        WEEK_PATH + "/confirm",
                        {
                            "body": {
                                "request_id": id_a,
                                "expected_version": version,
                            },
                            "token": token_a,
                        },
                    ),
                    (
                        1,
                        "POST",
                        WEEK_PATH + "/confirm",
                        {
                            "body": {
                                "request_id": id_b,
                                "expected_version": version,
                            },
                            "token": token_b,
                        },
                    ),
                ]
            )
            with self.subTest(round=round_index):
                self.assertEqual(
                    [response.status_code for response in responses], [200, 200]
                )
                snapshot = responses[0].json()
                self.assertEqual(responses[1].json(), snapshot)
                self.assertEqual(
                    snapshot["confirmation_version"], round_index + 1
                )
                self.assertEqual(snapshot["version"], version)
                self.assertIn(snapshot["confirmed_by"], ("林老师", "陈老师"))
                latest = self.client.get(WEEK_PATH, token=token_a).json()
                self.assertEqual(latest["version"], version)
                self.assertEqual(len(latest["confirmations"]), round_index + 1)
                self.assertEqual(
                    latest["confirmations"][0]["confirmation_id"],
                    snapshot["confirmation_id"],
                )
                for request_id, token in ((id_a, token_a), (id_b, token_b)):
                    receipt = self.client.get(
                        WEEK_PATH + "/operations/" + request_id, token=token
                    )
                    self.assertEqual(
                        receipt.json(), {"kind": "confirm", "result": snapshot}
                    )

    def test_concurrent_save_and_confirm_keep_version_invariants(self):
        token_a = self.login("a")
        token_b = self.login("b")
        for round_index in range(3):
            current = self.client.get(WEEK_PATH, token=token_a).json()
            version = current["version"]
            content = blank_content()
            content["days"][0]["morning_talk_topic"] = f"并发-{round_index}"
            save_id, confirm_id = new_id(), new_id()
            save_body = {
                "request_id": save_id,
                "expected_version": version,
                "content": content,
            }
            confirm_body = {
                "request_id": confirm_id,
                "expected_version": version,
            }
            save_resp, confirm_resp = self.run_concurrently(
                [
                    (0, "POST", WEEK_PATH + "/save", {"body": save_body, "token": token_a}),
                    (1, "POST", WEEK_PATH + "/confirm", {"body": confirm_body, "token": token_b}),
                ]
            )
            with self.subTest(round=round_index):
                self.assertEqual(save_resp.status_code, 200, save_resp.text())
                self.assertEqual(save_resp.json()["version"], version + 1)
                self.assertEqual(save_resp.json()["content"], content)
                self.assertIn(confirm_resp.status_code, (200, 409))
                latest = self.client.get(WEEK_PATH, token=token_a).json()
                self.assertEqual(latest["version"], version + 1)
                self.assertEqual(latest["content"], content)
                expected_count = len(current["confirmations"])
                if confirm_resp.status_code == 200:
                    expected_count += 1
                    snapshot = confirm_resp.json()
                    self.assertEqual(snapshot["version"], version)
                    self.assertEqual(snapshot["content"], current["content"])
                    self.assertEqual(
                        latest["confirmations"][0]["confirmation_id"],
                        snapshot["confirmation_id"],
                    )
                else:
                    self.assertIsInstance(confirm_resp.json()["detail"], str)
                self.assertEqual(len(latest["confirmations"]), expected_count)
                self.assertEqual(
                    save_resp.json()["confirmations"], latest["confirmations"]
                )
