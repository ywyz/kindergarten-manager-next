"""Synthetic weekly-plan save receipts with override proof metadata V2."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import unittest
import uuid
from datetime import date

from sqlalchemy import select

from app.local import (
    daily_plan_service,
    profile_service,
    weekly_plan_operations as operations,
    weekly_plan_service,
)
from app.local.errors import (
    LocalWeeklyInvalid,
    LocalWeeklyOperationConflict,
)
from app.local.models import (
    LocalProfile,
    LocalSettings,
    LocalTerm,
    LocalWeeklyPlanOperation,
)
from app.local.normalize import normalize_initialization
from app.local.weekly_plan_tokens import scope_hash
from tests.local.support import LocalTestCase

ANCHOR = date(2026, 9, 7)
DAY1 = date(2026, 9, 8)
DAY2 = date(2026, 9, 9)
V1_KEYS = {
    "schema_version",
    "weekly_plan_id",
    "draft_id",
    "draft_version",
    "confirmation_id",
    "confirmation_version",
    "snapshot_id",
    "token_id",
}
V2_KEYS = V1_KEYS | {"override_proof"}


def _adopted(topic: str, collective_name: str, focus_name: str) -> dict:
    return {
        "morning_talk": {"topic": topic, "questions": "你看到了什么"},
        "group_activity": {"theme": "树叶分类", "process": "观察"},
        "morning_games": [
            {
                "group_kind": "collective",
                "games": [{"name": collective_name}],
                "shared_objectives": "听信号行动",
                "guidance_points": "注意安全",
                "focus_guidance": "观察反应",
            }
        ],
        "post_group_games": [
            {
                "context_kind": "area",
                "area": "积木区",
                "games": [{"name": focus_name}],
                "objectives": "合作",
                "guidance": "协商",
                "support_strategy": "提供材料",
            }
        ],
    }


class WeeklyOverrideReceiptTests(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = self.make_runtime()
        self.session = self.runtime.session()
        self.addCleanup(self.session.close)
        profile_service.initialize(
            self.session,
            normalize_initialization(
                request_id=str(uuid.uuid4()),
                display_name="测试教师",
                class_name="中一班",
                grade="middle",
                term_name="秋季学期",
                start_date=ANCHOR.isoformat(),
                end_date="2026-10-30",
                school_name="测试幼儿园",
            ),
        )
        self.session.expire_all()
        self.profile = self.session.scalars(select(LocalProfile)).one()
        self.term = self.session.scalars(select(LocalTerm)).one()
        self.settings = self.session.get(LocalSettings, "singleton")
        self.scope = scope_hash("test-scope")
        self.launch = "test-launch"

    def _create_daily(
        self, plan_date: date, topic: str, collective_name: str, focus_name: str
    ) -> str:
        plan, created = daily_plan_service.create_or_open(
            self.session,
            plan_date=plan_date,
            raw_lesson_plan=None,
            adopted_content=_adopted(topic, collective_name, focus_name),
        )
        self.assertTrue(created)
        return plan["id"]

    def _create_weekly(self) -> dict:
        preview = weekly_plan_service.create_preview(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.launch,
            session_scope_hash=self.scope,
            term_id=self.term.id,
            week_anchor_date=ANCHOR,
        )
        result, created = weekly_plan_service.create_or_open(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.launch,
            session_scope_hash=self.scope,
            request_id=str(uuid.uuid4()),
            term_id=self.term.id,
            week_anchor_date=ANCHOR,
            expected_config_version=self.settings.config_version,
            context_token=preview["create_token"],
        )
        self.assertTrue(created)
        return result

    @staticmethod
    def _selector(candidate: dict) -> dict:
        return {
            key: candidate[key]
            for key in (
                "source_kind",
                "daily_plan_id",
                "content_id",
                "content_version",
                "content_hash",
                "section",
                "group_id",
                "game_id",
            )
        }

    def _candidate(self, plan_id: str, *, day: date, category: str) -> dict:
        detail = weekly_plan_service.get_detail(
            self.session, profile_id=self.profile.id, plan_id=plan_id
        )
        return next(
            item
            for item in detail["source_candidates"]
            if item["date"] == day.isoformat() and item["category"] == category
        )

    def _save(
        self, plan_id: str, version: int, patch: dict, *, request_id: str | None = None
    ) -> tuple[dict, str]:
        rid = request_id or str(uuid.uuid4())
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=rid,
            plan_id=plan_id,
            expected_draft_version=version,
            patch=patch,
        )
        return saved, rid

    def _receipt(self, request_id: str) -> LocalWeeklyPlanOperation:
        self.session.expire_all()
        return self.session.scalars(
            select(LocalWeeklyPlanOperation).where(
                LocalWeeklyPlanOperation.request_id == request_id
            )
        ).one()

    def _assert_v1_receipt(
        self, stored: LocalWeeklyPlanOperation, *, draft_id: str, draft_version: int
    ) -> None:
        self.assertEqual(stored.action, "save")
        self.assertEqual(set(stored.result_json), V1_KEYS)
        self.assertEqual(
            stored.result_json,
            {
                "schema_version": 1,
                "weekly_plan_id": stored.weekly_plan_id,
                "draft_id": draft_id,
                "draft_version": draft_version,
                "confirmation_id": None,
                "confirmation_version": None,
                "snapshot_id": None,
                "token_id": None,
            },
        )
        self.assertEqual(stored.result_draft_id, draft_id)
        self.assertEqual(stored.result_draft_version, draft_version)

    def test_manual_slot_with_other_day_override_uses_v2_proof(self) -> None:
        self._create_daily(DAY1, "秋天的树叶", "老狼老狼几点了", "搭建小桥")
        self._create_daily(DAY2, "秋天的果实", "老鹰捉小鸡", "果实分类")
        created = self._create_weekly()
        plan_id = created["weekly_plan_id"]
        day1_collective = self._candidate(
            plan_id, day=DAY1, category="collective"
        )
        day2_collective = self._candidate(
            plan_id, day=DAY2, category="collective"
        )
        day2_focus = self._candidate(plan_id, day=DAY2, category="focus")

        initial, initial_request_id = self._save(
            plan_id,
            1,
            {
                "outdoor_game_slots": {
                    "collective_1": self._selector(day1_collective),
                    "collective_2": self._selector(day2_collective),
                },
                "focus_area": self._selector(day2_focus),
            },
        )
        previous = initial["draft"]
        self.assertEqual(previous["version"], 2)
        self._assert_v1_receipt(
            self._receipt(initial_request_id),
            draft_id=previous["id"],
            draft_version=previous["version"],
        )
        old_slot = copy.deepcopy(
            previous["content"]["outdoor_game_slots"]["collective_2"]
        )

        client_key = f"manual-{uuid.uuid4().hex}"
        patch = {
            "outdoor_game_slots": {
                "free_choice_1": {
                    "source_kind": "manual",
                    "manual_item_id": None,
                    "client_key": client_key,
                    "name": "手工新游戏",
                    "shared_objectives": None,
                    "guidance_points": "手工指导",
                    "focus_guidance": "手工重点",
                },
                "collective_2": {
                    "source_kind": "teacher_override",
                    "name": "  改写后的游戏  ",
                    "shared_objectives": None,
                },
            }
        }
        request_id = str(uuid.uuid4())
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=request_id,
            plan_id=plan_id,
            expected_draft_version=previous["version"],
            patch=patch,
        )
        self.assertFalse(saved["replayed"])
        self.assertEqual(saved["draft"]["version"], previous["version"] + 1)
        content = saved["draft"]["content"]
        manual = content["outdoor_game_slots"]["free_choice_1"]
        self.assertEqual(manual["source_kind"], "manual")
        self.assertTrue(manual["manual_item_id"])
        self.assertNotEqual(manual["manual_item_id"], client_key)
        self.assertNotIn("client_key", manual)
        self.assertEqual(manual["name"], "手工新游戏")
        self.assertEqual(manual["shared_objectives"], "")
        edited = content["outdoor_game_slots"]["collective_2"]
        for key in (
            "source_kind",
            "daily_plan_id",
            "content_id",
            "content_version",
            "content_hash",
            "section",
            "group_id",
            "game_id",
        ):
            self.assertEqual(edited[key], old_slot[key], key)
        self.assertEqual(edited["name"], "改写后的游戏")
        self.assertEqual(edited["shared_objectives"], "")
        self.assertEqual(edited["guidance_points"], old_slot["guidance_points"])
        self.assertEqual(edited["focus_guidance"], old_slot["focus_guidance"])
        self.assertEqual(
            operations.changed_daily_overrides(
                previous["content"], content
            ),
            ["collective_2"],
        )

        stored = self._receipt(request_id)
        expected_fingerprint = operations.fingerprint(
            "save",
            {
                "plan_id": plan_id,
                "expected_draft_version": previous["version"],
                "patch": patch,
            },
        )
        self.assertEqual(stored.action, "save")
        self.assertEqual(stored.input_fingerprint, expected_fingerprint)
        self.assertEqual(stored.weekly_plan_id, plan_id)
        self.assertEqual(stored.result_draft_id, saved["draft"]["id"])
        self.assertEqual(
            stored.result_draft_version, saved["draft"]["version"]
        )
        expected_proof = operations.override_proof(
            profile_id=self.profile.id,
            plan_id=plan_id,
            request_id=request_id,
            input_fingerprint=expected_fingerprint,
            draft_id=saved["draft"]["id"],
            draft_version=saved["draft"]["version"],
            previous_hash=previous["content_hash"],
            draft_hash=saved["draft"]["content_hash"],
            keys=["collective_2"],
        )
        self.assertRegex(expected_proof, r"^[0-9a-f]{64}$")
        self.assertEqual(set(stored.result_json), V2_KEYS)
        self.assertEqual(
            stored.result_json,
            {
                "schema_version": 2,
                "weekly_plan_id": plan_id,
                "draft_id": saved["draft"]["id"],
                "draft_version": saved["draft"]["version"],
                "confirmation_id": None,
                "confirmation_version": None,
                "snapshot_id": None,
                "token_id": None,
                "override_proof": expected_proof,
            },
        )
        validated = operations.validate_metadata(
            stored.result_json,
            weekly_plan_id=stored.weekly_plan_id,
            draft_id=stored.result_draft_id,
            draft_version=stored.result_draft_version,
            confirmation_id=None,
            confirmation_version=None,
            snapshot_id=None,
            token_id=None,
            action="save",
        )
        self.assertEqual(validated["override_proof"], expected_proof)
        with self.assertRaises(LocalWeeklyInvalid):
            operations.validate_metadata(
                stored.result_json,
                weekly_plan_id=stored.weekly_plan_id,
                draft_id=stored.result_draft_id,
                draft_version=stored.result_draft_version,
                confirmation_id=None,
                confirmation_version=None,
                snapshot_id=None,
                token_id=None,
            )
        serialized = json.dumps(
            stored.result_json, ensure_ascii=False, sort_keys=True
        )
        for hidden in (
            client_key,
            "手工新游戏",
            "改写后的游戏",
            old_slot["daily_plan_id"],
            old_slot["content_id"],
            old_slot["group_id"],
            old_slot["game_id"],
        ):
            self.assertNotIn(hidden, serialized)

        unchanged = copy.deepcopy(stored.result_json)
        replay = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=request_id,
            plan_id=plan_id,
            expected_draft_version=previous["version"],
            patch=copy.deepcopy(patch),
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["operation_id"], saved["operation_id"])
        self.assertEqual(replay["draft"]["id"], saved["draft"]["id"])
        self.assertEqual(replay["draft"]["version"], saved["draft"]["version"])
        self.assertEqual(self._receipt(request_id).result_json, unchanged)

        with self.assertRaises(LocalWeeklyOperationConflict):
            weekly_plan_service.save_draft(
                self.session,
                profile_id=self.profile.id,
                request_id=request_id,
                plan_id=plan_id,
                expected_draft_version=previous["version"],
                patch={"theme": "异载荷冲突"},
            )
        self.assertEqual(self._receipt(request_id).result_json, unchanged)
        detail = weekly_plan_service.get_detail(
            self.session, profile_id=self.profile.id, plan_id=plan_id
        )
        self.assertEqual(detail["draft"]["id"], saved["draft"]["id"])
        self.assertEqual(detail["draft"]["version"], saved["draft"]["version"])

    def test_multiple_daily_overrides_include_sorted_keys(self) -> None:
        self._create_daily(DAY1, "秋天的树叶", "老狼老狼几点了", "搭建小桥")
        self._create_daily(DAY2, "秋天的果实", "老鹰捉小鸡", "果实分类")
        created = self._create_weekly()
        plan_id = created["weekly_plan_id"]
        initial, _ = self._save(
            plan_id,
            1,
            {
                "outdoor_game_slots": {
                    "collective_1": self._selector(
                        self._candidate(plan_id, day=DAY1, category="collective")
                    ),
                    "collective_2": self._selector(
                        self._candidate(plan_id, day=DAY2, category="collective")
                    ),
                },
                "focus_area": self._selector(
                    self._candidate(plan_id, day=DAY2, category="focus")
                ),
            },
        )
        previous = initial["draft"]
        patch = {
            "outdoor_game_slots": {
                "collective_2": {
                    "source_kind": "teacher_override",
                    "guidance_points": "只改指导",
                },
                "collective_1": {
                    "source_kind": "teacher_override",
                    "name": "  改名一  ",
                },
            },
            "focus_area": {
                "source_kind": "teacher_override",
                "support_strategy": "改支持策略",
            },
        }
        request_id = str(uuid.uuid4())
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=request_id,
            plan_id=plan_id,
            expected_draft_version=previous["version"],
            patch=patch,
        )
        keys = ["collective_1", "collective_2", "focus_area"]
        self.assertEqual(
            operations.changed_daily_overrides(
                previous["content"], saved["draft"]["content"]
            ),
            keys,
        )
        stored = self._receipt(request_id)
        self.assertEqual(set(stored.result_json), V2_KEYS)
        expected_proof = operations.override_proof(
            profile_id=self.profile.id,
            plan_id=plan_id,
            request_id=request_id,
            input_fingerprint=stored.input_fingerprint,
            draft_id=stored.result_draft_id,
            draft_version=stored.result_draft_version,
            previous_hash=previous["content_hash"],
            draft_hash=saved["draft"]["content_hash"],
            keys=keys,
        )
        self.assertEqual(stored.result_json["override_proof"], expected_proof)
        self.assertEqual(
            saved["draft"]["content"]["focus_area"]["support_strategy"],
            "改支持策略",
        )

    def test_reselect_back_with_edit_uses_full_changed_keys_and_reselect_only_v1(
        self,
    ) -> None:
        self._create_daily(DAY1, "秋天的树叶", "老狼老狼几点了", "搭建小桥")
        self._create_daily(DAY2, "秋天的果实", "老鹰捉小鸡", "果实分类")
        created = self._create_weekly()
        plan_id = created["weekly_plan_id"]
        day1 = self._candidate(plan_id, day=DAY1, category="collective")
        day2 = self._candidate(plan_id, day=DAY2, category="collective")
        selector1 = self._selector(day1)
        selector2 = self._selector(day2)
        initial, initial_rid = self._save(
            plan_id,
            1,
            {
                "outdoor_game_slots": {
                    "collective_1": selector1,
                    "collective_2": selector2,
                }
            },
        )
        self._assert_v1_receipt(
            self._receipt(initial_rid),
            draft_id=initial["draft"]["id"],
            draft_version=initial["draft"]["version"],
        )
        original_name = initial["draft"]["content"]["outdoor_game_slots"][
            "collective_1"
        ]["name"]
        self.assertEqual(original_name, "老狼老狼几点了")

        edited, edited_rid = self._save(
            plan_id,
            initial["draft"]["version"],
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "name": "临时改写",
                    }
                }
            },
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                initial["draft"]["content"], edited["draft"]["content"]
            ),
            ["collective_1"],
        )
        stored_edit = self._receipt(edited_rid)
        self.assertEqual(set(stored_edit.result_json), V2_KEYS)
        self.assertEqual(
            stored_edit.result_json["override_proof"],
            operations.override_proof(
                profile_id=self.profile.id,
                plan_id=plan_id,
                request_id=edited_rid,
                input_fingerprint=stored_edit.input_fingerprint,
                draft_id=stored_edit.result_draft_id,
                draft_version=stored_edit.result_draft_version,
                previous_hash=initial["draft"]["content_hash"],
                draft_hash=edited["draft"]["content_hash"],
                keys=["collective_1"],
            ),
        )

        reselected, reselected_rid = self._save(
            plan_id,
            edited["draft"]["version"],
            {"outdoor_game_slots": {"collective_1": selector1}},
        )
        self.assertEqual(
            reselected["draft"]["version"], edited["draft"]["version"] + 1
        )
        self.assertEqual(
            reselected["draft"]["content"]["outdoor_game_slots"][
                "collective_1"
            ]["name"],
            original_name,
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                edited["draft"]["content"], reselected["draft"]["content"]
            ),
            ["collective_1"],
        )
        reselected_stored = self._receipt(reselected_rid)
        self.assertNotIn("override_proof", reselected_stored.result_json)
        self._assert_v1_receipt(
            reselected_stored,
            draft_id=reselected["draft"]["id"],
            draft_version=reselected["draft"]["version"],
        )

        same_reselect, same_rid = self._save(
            plan_id,
            reselected["draft"]["version"],
            {"outdoor_game_slots": {"collective_1": selector1}},
        )
        self.assertEqual(same_reselect["draft"]["id"], reselected["draft"]["id"])
        self.assertEqual(
            same_reselect["draft"]["version"],
            reselected["draft"]["version"],
        )
        self._assert_v1_receipt(
            self._receipt(same_rid),
            draft_id=reselected["draft"]["id"],
            draft_version=reselected["draft"]["version"],
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                reselected["draft"]["content"],
                same_reselect["draft"]["content"],
            ),
            [],
        )

        reedited, reedited_rid = self._save(
            plan_id,
            same_reselect["draft"]["version"],
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "name": "再次临时",
                    }
                }
            },
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                same_reselect["draft"]["content"],
                reedited["draft"]["content"],
            ),
            ["collective_1"],
        )
        self.assertEqual(set(self._receipt(reedited_rid).result_json), V2_KEYS)

        composite_patch = {
            "outdoor_game_slots": {
                "collective_1": copy.deepcopy(selector1),
                "collective_2": {
                    "source_kind": "teacher_override",
                    "name": "集体二新名",
                },
            }
        }
        composite_rid = str(uuid.uuid4())
        composite = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=composite_rid,
            plan_id=plan_id,
            expected_draft_version=reedited["draft"]["version"],
            patch=composite_patch,
        )
        self.assertEqual(
            composite["draft"]["version"], reedited["draft"]["version"] + 1
        )
        changed_keys = ["collective_1", "collective_2"]
        self.assertEqual(
            operations.changed_daily_overrides(
                reedited["draft"]["content"], composite["draft"]["content"]
            ),
            changed_keys,
        )
        composite_slots = composite["draft"]["content"]["outdoor_game_slots"]
        self.assertEqual(
            composite_slots["collective_1"]["name"], original_name
        )
        self.assertEqual(
            composite_slots["collective_2"]["name"], "集体二新名"
        )
        stored = self._receipt(composite_rid)
        self.assertEqual(set(stored.result_json), V2_KEYS)
        expected_proof = operations.override_proof(
            profile_id=self.profile.id,
            plan_id=plan_id,
            request_id=composite_rid,
            input_fingerprint=stored.input_fingerprint,
            draft_id=stored.result_draft_id,
            draft_version=stored.result_draft_version,
            previous_hash=reedited["draft"]["content_hash"],
            draft_hash=composite["draft"]["content_hash"],
            keys=changed_keys,
        )
        self.assertEqual(stored.result_json["override_proof"], expected_proof)
        self.assertNotEqual(
            stored.result_json["override_proof"],
            operations.override_proof(
                profile_id=self.profile.id,
                plan_id=plan_id,
                request_id=composite_rid,
                input_fingerprint=stored.input_fingerprint,
                draft_id=stored.result_draft_id,
                draft_version=stored.result_draft_version,
                previous_hash=reedited["draft"]["content_hash"],
                draft_hash=composite["draft"]["content_hash"],
                keys=["collective_2"],
            ),
        )
        unchanged = copy.deepcopy(stored.result_json)
        replay = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=composite_rid,
            plan_id=plan_id,
            expected_draft_version=reedited["draft"]["version"],
            patch=copy.deepcopy(composite_patch),
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(self._receipt(composite_rid).result_json, unchanged)
        with self.assertRaises(LocalWeeklyOperationConflict):
            weekly_plan_service.save_draft(
                self.session,
                profile_id=self.profile.id,
                request_id=composite_rid,
                plan_id=plan_id,
                expected_draft_version=reedited["draft"]["version"],
                patch={"theme": "异载荷冲突"},
            )
        self.assertEqual(self._receipt(composite_rid).result_json, unchanged)

    def test_theme_noop_whitespace_and_manual_saves_stay_v1(self) -> None:
        self._create_daily(DAY1, "秋天的树叶", "老狼老狼几点了", "搭建小桥")
        created = self._create_weekly()
        plan_id = created["weekly_plan_id"]
        initial, initial_request_id = self._save(
            plan_id,
            1,
            {
                "outdoor_game_slots": {
                    "collective_1": self._selector(
                        self._candidate(plan_id, day=DAY1, category="collective")
                    )
                }
            },
        )
        previous = initial["draft"]
        self._assert_v1_receipt(
            self._receipt(initial_request_id),
            draft_id=previous["id"],
            draft_version=previous["version"],
        )

        theme_saved, theme_request_id = self._save(
            plan_id, previous["version"], {"theme": "只改主题"}
        )
        self.assertEqual(theme_saved["draft"]["version"], previous["version"] + 1)
        self._assert_v1_receipt(
            self._receipt(theme_request_id),
            draft_id=theme_saved["draft"]["id"],
            draft_version=theme_saved["draft"]["version"],
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                previous["content"], theme_saved["draft"]["content"]
            ),
            [],
        )

        old_slot = copy.deepcopy(
            theme_saved["draft"]["content"]["outdoor_game_slots"]["collective_1"]
        )
        whitespace_patch = {
            "theme": "又改主题",
            "outdoor_game_slots": {
                "collective_1": {
                    "source_kind": "teacher_override",
                    "name": f"  {old_slot['name']}  ",
                }
            },
        }
        whitespace_saved, whitespace_request_id = self._save(
            plan_id, theme_saved["draft"]["version"], whitespace_patch
        )
        self.assertEqual(
            whitespace_saved["draft"]["version"],
            theme_saved["draft"]["version"] + 1,
        )
        self.assertEqual(
            whitespace_saved["draft"]["content"]["outdoor_game_slots"][
                "collective_1"
            ],
            old_slot,
        )
        self._assert_v1_receipt(
            self._receipt(whitespace_request_id),
            draft_id=whitespace_saved["draft"]["id"],
            draft_version=whitespace_saved["draft"]["version"],
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                theme_saved["draft"]["content"],
                whitespace_saved["draft"]["content"],
            ),
            [],
        )

        noop_saved, noop_request_id = self._save(
            plan_id, whitespace_saved["draft"]["version"], {"theme": "又改主题"}
        )
        self.assertEqual(noop_saved["draft"]["id"], whitespace_saved["draft"]["id"])
        self.assertEqual(
            noop_saved["draft"]["version"],
            whitespace_saved["draft"]["version"],
        )
        self._assert_v1_receipt(
            self._receipt(noop_request_id),
            draft_id=whitespace_saved["draft"]["id"],
            draft_version=whitespace_saved["draft"]["version"],
        )

        manual_patch = {
            "outdoor_game_slots": {
                "free_choice_1": {
                    "source_kind": "manual",
                    "manual_item_id": None,
                    "client_key": f"manual-{uuid.uuid4().hex}",
                    "name": "手工新游戏",
                    "shared_objectives": None,
                    "guidance_points": "手工指导",
                    "focus_guidance": "手工重点",
                }
            }
        }
        manual_saved, manual_request_id = self._save(
            plan_id, noop_saved["draft"]["version"], manual_patch
        )
        self.assertEqual(
            manual_saved["draft"]["version"], noop_saved["draft"]["version"] + 1
        )
        self._assert_v1_receipt(
            self._receipt(manual_request_id),
            draft_id=manual_saved["draft"]["id"],
            draft_version=manual_saved["draft"]["version"],
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                noop_saved["draft"]["content"],
                manual_saved["draft"]["content"],
            ),
            [],
        )
        manual_id = manual_saved["draft"]["content"]["outdoor_game_slots"][
            "free_choice_1"
        ]["manual_item_id"]
        manual_edit = {
            "outdoor_game_slots": {
                "free_choice_1": {
                    "source_kind": "manual",
                    "manual_item_id": manual_id,
                    "client_key": None,
                    "name": "手工改名",
                    "shared_objectives": "手工目标2",
                    "guidance_points": "手工指导2",
                    "focus_guidance": "手工重点2",
                }
            }
        }
        manual_edited, edit_request_id = self._save(
            plan_id, manual_saved["draft"]["version"], manual_edit
        )
        self.assertEqual(
            manual_edited["draft"]["version"],
            manual_saved["draft"]["version"] + 1,
        )
        edited_slot = manual_edited["draft"]["content"]["outdoor_game_slots"][
            "free_choice_1"
        ]
        self.assertEqual(edited_slot["manual_item_id"], manual_id)
        self.assertEqual(edited_slot["name"], "手工改名")
        self._assert_v1_receipt(
            self._receipt(edit_request_id),
            draft_id=manual_edited["draft"]["id"],
            draft_version=manual_edited["draft"]["version"],
        )
        self.assertEqual(
            operations.changed_daily_overrides(
                manual_saved["draft"]["content"],
                manual_edited["draft"]["content"],
            ),
            [],
        )


class WeeklyOverrideProofPureTests(unittest.TestCase):
    BASE = {
        "profile_id": "profile-1",
        "plan_id": "plan-1",
        "request_id": "request-1",
        "input_fingerprint": "f" * 64,
        "draft_id": "draft-1",
        "draft_version": 3,
        "previous_hash": "a" * 64,
        "draft_hash": "b" * 64,
        "keys": ["collective_1", "focus_area"],
    }

    @staticmethod
    def _slot(**overrides) -> dict:
        value = {
            "source_kind": "daily_plan",
            "manual_item_id": None,
            "daily_plan_id": "daily-1",
            "content_id": "content-1",
            "content_version": 1,
            "content_hash": "a" * 64,
            "section": "morning_games",
            "group_id": "group-1",
            "game_id": "game-1",
            "name": "游戏",
            "shared_objectives": "目标",
            "guidance_points": "指导",
            "focus_guidance": "重点",
        }
        value.update(overrides)
        return value

    @staticmethod
    def _focus(**overrides) -> dict:
        value = {
            "source_kind": "daily_plan",
            "manual_item_id": None,
            "daily_plan_id": "daily-1",
            "content_id": "content-1",
            "content_version": 1,
            "content_hash": "a" * 64,
            "section": "post_group_games",
            "group_id": "group-1",
            "game_id": "game-1",
            "context_kind": "area",
            "area": "积木区",
            "name": "重点游戏",
            "objectives": "目标",
            "guidance": "指导",
            "support_strategy": "支持",
        }
        value.update(overrides)
        return value

    def _content(self) -> dict:
        return {
            "outdoor_game_slots": {
                "collective_1": self._slot(),
                "collective_2": self._slot(name="第二个游戏"),
                "free_choice_1": None,
            },
            "focus_area": self._focus(),
        }

    def test_override_proof_is_fixed_domain_canonical_digest(self) -> None:
        proof = operations.override_proof(**self.BASE)
        payload = {
            **{key: value for key, value in self.BASE.items() if key != "keys"},
            "keys": ["collective_1", "focus_area"],
        }
        expected = hashlib.sha256(
            b"kgm-weekly-plan-override-proof-v1\x00"
            + json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        self.assertEqual(proof, expected)
        self.assertIsNotNone(re.fullmatch(r"[0-9a-f]{64}", proof))

    def test_override_proof_normalizes_keys_and_changes_for_every_field(self) -> None:
        baseline = operations.override_proof(**self.BASE)
        reordered = operations.override_proof(
            **{
                **self.BASE,
                "keys": ["focus_area", "collective_1", "focus_area"],
            }
        )
        self.assertEqual(reordered, baseline)
        self.assertEqual(
            operations.override_proof(
                **{**self.BASE, "keys": ("focus_area", "collective_1")}
            ),
            baseline,
        )
        for index, field in enumerate(
            (
                "profile_id",
                "plan_id",
                "request_id",
                "input_fingerprint",
                "draft_id",
                "draft_version",
                "previous_hash",
                "draft_hash",
            )
        ):
            changed = dict(self.BASE)
            if field == "draft_version":
                changed[field] = self.BASE[field] + 1
            else:
                changed[field] = f"{self.BASE[field]}-{index}"
            with self.subTest(field=field):
                self.assertNotEqual(
                    operations.override_proof(**changed), baseline
                )
        self.assertNotEqual(
            operations.override_proof(**{**self.BASE, "keys": ["collective_1"]}),
            baseline,
        )
        self.assertEqual(
            operations.override_proof(
                **{
                    **self.BASE,
                    "keys": [
                        "focus_area",
                        "free_choice_1",
                        "collective_2",
                        "collective_1",
                    ],
                }
            ),
            operations.override_proof(
                **{
                    **self.BASE,
                    "keys": [
                        "collective_1",
                        "collective_2",
                        "free_choice_1",
                        "focus_area",
                    ],
                }
            ),
        )

    def test_override_proof_rejects_empty_and_unknown_keys(self) -> None:
        for keys in (
            [],
            (),
            set(),
            "collective_1",
            ["collective_1", "unknown"],
            ["collective_1", 1],
            None,
            1,
            {"collective_1": True},
        ):
            with self.subTest(keys=keys):
                with self.assertRaises(LocalWeeklyInvalid):
                    operations.override_proof(**{**self.BASE, "keys": keys})

    def test_changed_daily_overrides_reports_sorted_same_identity_changes(
        self,
    ) -> None:
        previous = self._content()
        current = self._content()
        current["outdoor_game_slots"]["collective_2"]["name"] = "改名的游戏"
        current["focus_area"]["guidance"] = "改后的指导"
        self.assertEqual(
            operations.changed_daily_overrides(previous, current),
            ["collective_2", "focus_area"],
        )
        before_previous = copy.deepcopy(previous)
        before_current = copy.deepcopy(current)
        operations.changed_daily_overrides(previous, current)
        self.assertEqual(previous, before_previous)
        self.assertEqual(current, before_current)

        previous["outdoor_game_slots"]["free_choice_1"] = self._slot(
            name="原自选"
        )
        current["outdoor_game_slots"]["collective_1"]["name"] = "改一"
        current["outdoor_game_slots"]["free_choice_1"] = self._slot(
            name="新增自选"
        )
        self.assertEqual(
            operations.changed_daily_overrides(previous, current),
            ["collective_1", "collective_2", "focus_area", "free_choice_1"],
        )
        self.assertEqual(
            operations.changed_daily_overrides(previous, previous), []
        )

    def test_changed_daily_overrides_requires_daily_identity_and_section(
        self,
    ) -> None:
        previous = self._content()
        for field, value in (
            ("daily_plan_id", "daily-2"),
            ("content_id", "content-2"),
            ("content_version", 2),
            ("content_hash", "c" * 64),
            ("group_id", "group-2"),
            ("game_id", "game-2"),
            ("section", "post_group_games"),
        ):
            with self.subTest(field=field):
                current = self._content()
                current["outdoor_game_slots"]["collective_1"]["name"] = "改名"
                current["outdoor_game_slots"]["collective_1"][field] = value
                self.assertEqual(
                    operations.changed_daily_overrides(previous, current), []
                )
        current = self._content()
        current["outdoor_game_slots"]["collective_1"]["source_kind"] = (
            "ai_supplement"
        )
        current["outdoor_game_slots"]["collective_1"]["name"] = "AI 改名"
        for field in (
            "manual_item_id",
            "daily_plan_id",
            "content_id",
            "content_version",
            "content_hash",
            "section",
            "group_id",
            "game_id",
        ):
            current["outdoor_game_slots"]["collective_1"][field] = None
        self.assertEqual(
            operations.changed_daily_overrides(previous, current), []
        )
        current = self._content()
        current["outdoor_game_slots"]["collective_1"]["source_kind"] = "manual"
        current["outdoor_game_slots"]["collective_1"]["name"] = "手工改名"
        self.assertEqual(
            operations.changed_daily_overrides(previous, current), []
        )
        current = self._content()
        current["outdoor_game_slots"]["collective_1"] = None
        self.assertEqual(
            operations.changed_daily_overrides(previous, current), []
        )
        with self.assertRaises(LocalWeeklyInvalid):
            operations.changed_daily_overrides(previous, [])

    def test_validate_metadata_v1_unchanged_and_v2_save_only(self) -> None:
        fields = {
            "weekly_plan_id": "plan-1",
            "draft_id": "draft-1",
            "draft_version": 2,
            "confirmation_id": None,
            "confirmation_version": None,
            "snapshot_id": None,
            "token_id": None,
        }
        v1 = {"schema_version": 1, **fields}
        self.assertEqual(
            operations.validate_metadata(v1, **fields),
            fields,
        )
        self.assertEqual(
            operations.validate_metadata(v1, **fields, action="save"),
            fields,
        )
        self.assertEqual(
            operations.validate_metadata(v1, **fields, action="create"),
            fields,
        )
        proof = "a" * 64
        v2 = {"schema_version": 2, **fields, "override_proof": proof}
        expected_v2 = {**fields, "override_proof": proof}
        self.assertEqual(
            operations.validate_metadata(v2, **fields, action="save"),
            expected_v2,
        )
        for action in (None, "", "create", "refresh", "SAVE"):
            with self.subTest(action=action):
                with self.assertRaises(LocalWeeklyInvalid):
                    operations.validate_metadata(
                        v2, **fields, action=action
                    )
        for bad_proof in (
            None,
            1,
            "A" * 64,
            "a" * 63,
            "a" * 65,
            "g" * 64,
            " " + "a" * 64,
            ["a" * 64],
        ):
            with self.subTest(proof=bad_proof):
                with self.assertRaises(LocalWeeklyInvalid):
                    operations.validate_metadata(
                        {**v2, "override_proof": bad_proof},
                        **fields,
                        action="save",
                    )
        for bad in (
            {key: value for key, value in v2.items() if key != "override_proof"},
            {**v2, "extra": True},
            {**v1, "override_proof": proof},
            {**v2, "schema_version": True},
            {**v2, "schema_version": 3},
            {**v2, "schema_version": 2.0},
            {**v2, "schema_version": "2"},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(LocalWeeklyInvalid):
                    operations.validate_metadata(bad, **fields, action="save")
        with self.assertRaises(LocalWeeklyInvalid):
            operations.validate_metadata(
                v2, **{**fields, "draft_id": "other"}, action="save"
            )
        with self.assertRaises(LocalWeeklyInvalid):
            operations.validate_metadata(
                {**v2, "draft_version": None},
                **{**fields, "draft_version": None},
                action="save",
            )
        with self.assertRaises(LocalWeeklyInvalid):
            operations.validate_metadata(None, **fields, action="save")
