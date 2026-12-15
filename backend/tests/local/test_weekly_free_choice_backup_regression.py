"""2026-12-15 regression: daily-source free-choice objective repair and backup.

Covers the real write path: a daily morning_games free_choice group with a name
and an empty shared objective, scoped AI objective generation, adoption which
keeps the daily source identity, confirmation, export, a later unrelated theme
edit, and local backup validation.  Also rejects evidence-free source bends.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import unittest
import uuid
from datetime import date

from sqlalchemy import select

from app.local import (
    ai_config_service,
    ai_task_service,
    backup_validate,
    daily_plan_service,
    profile_service,
    weekly_ai_adoption,
    weekly_ai_service,
    weekly_plan_content,
    weekly_plan_service,
)
from app.local.models import (
    LocalAICandidate,
    LocalProfile,
    LocalSettings,
    LocalTerm,
    LocalWeeklyPlanContent,
)
from app.local.normalize import normalize_initialization
from app.local.weekly_plan_tokens import scope_hash
from tests.local.support import LocalTestCase

ANCHOR = date(2026, 9, 7)
DAY = date(2026, 9, 8)
FREE_NAME = "自选骑行闯关"


class WeeklyFreeChoiceBackupRegressionTests(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = self.make_runtime()
        self.runtime.launch_id = str(uuid.uuid4())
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
        self.session.commit()
        self.profile = self.session.scalars(select(LocalProfile)).one()
        self.term = self.session.scalars(select(LocalTerm)).one()
        self.settings = self.session.get(LocalSettings, "singleton")
        ai_config_service.patch_config(
            self.session,
            expected_ai_config_version=0,
            base_url="https://api.example.com/v1",
            model="test-model",
            secret="test-secret",
            secret_provided=True,
            request_id=str(uuid.uuid4()),
            credential_root=self.runtime.credential_root,
        )
        self.session.commit()
        daily_plan_service.create_or_open(
            self.session,
            plan_date=DAY,
            raw_lesson_plan=None,
            adopted_content={
                "morning_talk": {"topic": "秋天"},
                "group_activity": {
                    "theme": "树叶",
                    "objectives": "观察",
                    "process": "看一看",
                },
                "morning_games": [
                    {
                        "group_kind": "collective",
                        "games": [{"name": "老狼老狼几点了"}],
                        "shared_objectives": "听信号",
                        "guidance_points": "注意安全",
                        "focus_guidance": "观察反应",
                    },
                    {
                        "group_kind": "free_choice",
                        "games": [{"name": FREE_NAME}],
                        "shared_objectives": "",
                        "guidance_points": "教师指导",
                        "focus_guidance": "教师重点",
                    },
                ],
                "post_group_games": [
                    {
                        "context_kind": "area",
                        "area": "积木区",
                        "games": [{"name": "搭小桥"}],
                        "objectives": "合作",
                        "guidance": "协商",
                        "support_strategy": "提供材料",
                    }
                ],
            },
        )
        self.session.commit()
        preview = weekly_plan_service.create_preview(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.runtime.launch_id,
            session_scope_hash=scope_hash("scope"),
            term_id=self.term.id,
            week_anchor_date=ANCHOR,
        )
        result, created = weekly_plan_service.create_or_open(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.runtime.launch_id,
            session_scope_hash=scope_hash("scope"),
            request_id=str(uuid.uuid4()),
            term_id=self.term.id,
            week_anchor_date=ANCHOR,
            expected_config_version=self.settings.config_version,
            context_token=preview["create_token"],
        )
        self.assertTrue(created)
        self.session.commit()
        self.plan_id = result["weekly_plan_id"]
        self.version = result["draft"]["version"]

    def _select_daily_free_choice(self) -> dict:
        detail = weekly_plan_service.get_detail(
            self.session, profile_id=self.profile.id, plan_id=self.plan_id
        )
        source = next(
            item
            for item in detail["source_candidates"]
            if item["category"] == "free_choice" and item["date"] == DAY.isoformat()
        )
        selector = {
            key: source[key]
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
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            patch={"outdoor_game_slots": {"free_choice_1": selector}},
        )
        self.version = saved["draft"]["version"]
        return saved

    def _adopt_scoped_free_choice(self, objective: str, *, edit=None) -> dict:
        result, created = weekly_ai_service.create_weekly_tasks(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=self.version,
            operation_kind=weekly_ai_service.GAMES,
            task_specs=[
                weekly_ai_service.WeeklyTaskSpec(
                    "weekly_games_select", "games"
                )
            ],
            game_scope="free_choice_1",
        )
        self.assertTrue(created)
        claim = ai_task_service.claim_next(
            self.runtime, now=ai_task_service._now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertEqual(claim.payload.get("game_scope"), "free_choice_1")
        self.assertEqual(
            claim.payload["existing_free_choice"]["name"], FREE_NAME
        )
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(
                self.session, claim, ai_task_service._now()
            )
        )
        slots = {
            "collective_1": None,
            "collective_2": None,
            "free_choice_1": {
                "kind": "ai_supplement",
                "name": FREE_NAME,
                "shared_objectives": objective,
                "guidance_points": "模型指导",
                "focus_guidance": "模型重点",
                "basis_handles": [],
            },
        }
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(
                        {"outdoor_game_slots": slots, "focus_area": None},
                        ensure_ascii=False,
                    ),
                },
                ai_task_service._now(),
            )
        )
        candidate = self.session.scalars(
            select(LocalAICandidate).where(
                LocalAICandidate.task_id == claim.task_id
            )
        ).one()
        selection = {"candidate_id": candidate.id, "target": "games"}
        if edit is not None:
            selection["edit"] = edit
        preview = weekly_ai_adoption.preview_adoption(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            selections=[selection],
            launch_id=self.runtime.launch_id,
            session_scope_hash=scope_hash("scope"),
        )
        adopted = weekly_ai_adoption.adopt(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=self.version,
            preview_token=preview["preview_token"],
            launch_id=self.runtime.launch_id,
            session_scope_hash=scope_hash("scope"),
        )
        self.version = adopted["draft"]["version"]
        return adopted

    def _copy_db(self, name: str):
        target = self.tmp_root / name
        source = sqlite3.connect(str(self.runtime.db_path))
        dest = sqlite3.connect(str(target))
        try:
            source.backup(dest)
        finally:
            dest.close()
            source.close()
        return target

    def _validate(self, path) -> dict:
        scratch = self.tmp_root / "scratch"
        scratch.mkdir(exist_ok=True)
        return backup_validate.validate_database(
            path,
            migrate_old=False,
            require_current=True,
            scratch_dir=scratch,
        )

    def _tamper_latest_content(self, path, mutate) -> None:
        connection = sqlite3.connect(str(path))
        try:
            row = connection.execute(
                "SELECT id, weekly_plan_id, content_json FROM "
                "local_weekly_plan_contents ORDER BY version DESC, id DESC LIMIT 1"
            ).fetchone()
            content = json.loads(row[2])
            mutate(content)
            content = weekly_plan_content.validate_content(content)
            connection.execute(
                "UPDATE local_weekly_plan_contents SET content_json=?, content_hash=? "
                "WHERE id=?",
                (
                    json.dumps(content, ensure_ascii=False),
                    weekly_plan_content.content_hash(content),
                    row[0],
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def test_real_repair_backup_validation_and_tamper_rejection(self) -> None:
        self._select_daily_free_choice()
        adopted = self._adopt_scoped_free_choice(
            "能选择自己的骑行路线；能控制速度绕过障碍；能和同伴轮流骑行"
        )
        content = self.session.get(LocalWeeklyPlanContent, adopted["draft"]["id"])
        slot = copy.deepcopy(
            content.content_json["outdoor_game_slots"]["free_choice_1"]
        )
        self.assertEqual(slot["source_kind"], "daily_plan")
        self.assertEqual(slot["name"], FREE_NAME)
        self.assertEqual(slot["guidance_points"], "教师指导")
        self.assertEqual(slot["focus_guidance"], "教师重点")
        self.assertEqual(
            weekly_plan_content.parse_free_choice_objective_points(
                slot["shared_objectives"]
            ),
            ["能选择自己的骑行路线", "能控制速度绕过障碍", "能和同伴轮流骑行"],
        )
        provenance = content.content_json["ai_provenance"]["game_scopes"][
            "free_choice_1"
        ]
        self.assertEqual(
            provenance["adopted_value"]["outdoor_game_slots"]["free_choice_1"][
                "source_kind"
            ],
            "daily_plan",
        )

        # Confirm and export preview retains the stored objective verbatim.
        confirmation = weekly_plan_service.confirmation_preview(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.runtime.launch_id,
            session_scope_hash=scope_hash("scope"),
            plan_id=self.plan_id,
            expected_draft_version=self.version,
        )
        weekly_plan_service.confirm(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            launch_id=self.runtime.launch_id,
            session_scope_hash=scope_hash("scope"),
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            context_token=confirmation["preview_token"],
            ack_missing=True,
            ack_stale=True,
        )
        self._validate(self._copy_db("after-adopt-confirm.db"))

        # A later unrelated edit (theme) must keep the same evidence valid.
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            patch={"theme": "修改后的主题"},
        )
        self.version = saved["draft"]["version"]
        self._validate(self._copy_db("after-theme-edit.db"))

        # Evidence-free objective tampering is refused.
        no_evidence = self._copy_db("tamper-no-evidence.db")
        self._tamper_latest_content(
            no_evidence,
            lambda body: body["ai_provenance"].pop("game_scopes", None),
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(no_evidence)

        # Renaming the daily-sourced game is refused.
        def mark_manual(body):
            body["ai_provenance"]["game_scopes"]["free_choice_1"][
                "manual_edited"
            ] = True

        renamed = self._copy_db("tamper-rename.db")

        def mutate_rename(body):
            body["outdoor_game_slots"]["free_choice_1"]["name"] = "被改名的游戏"
            mark_manual(body)

        self._tamper_latest_content(renamed, mutate_rename)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(renamed)

        # Guidance mismatch is refused.
        guidance = self._copy_db("tamper-guidance.db")

        def mutate_guidance(body):
            body["outdoor_game_slots"]["free_choice_1"][
                "guidance_points"
            ] = "被篡改的指导"
            mark_manual(body)

        self._tamper_latest_content(guidance, mutate_guidance)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(guidance)

        # Source identity mismatch is refused.
        source_mismatch = self._copy_db("tamper-source.db")

        def mutate_source(body):
            body["outdoor_game_slots"]["free_choice_1"][
                "group_id"
            ] = "another-group"
            mark_manual(body)

        self._tamper_latest_content(source_mismatch, mutate_source)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(source_mismatch)

    def test_adoption_time_edit_contract_remains_valid_and_provenance_only_forgery_rejected(self) -> None:
        self._select_daily_free_choice()
        edited_objective = "1. 能选择路线\n2. 能控制速度\n3. 能轮流游戏"
        adopted = self._adopt_scoped_free_choice(
            "1. 能选路线\n2. 能控速度\n3. 能轮流",
            edit={
                "outdoor_game_slots": {
                    "free_choice_1": {"shared_objectives": edited_objective}
                }
            },
        )
        content = self.session.get(LocalWeeklyPlanContent, adopted["draft"]["id"])
        slot = content.content_json["outdoor_game_slots"]["free_choice_1"]
        self.assertEqual(slot["source_kind"], "daily_plan")
        self.assertEqual(slot["shared_objectives"], edited_objective)
        self._validate(self._copy_db("edited-adoption.db"))

        # Forging the adopted receipt without matching the adoption draft's
        # content slot must be refused (not self-proved from the target value).
        forged = self._copy_db("forged-adoption-receipt.db")

        def mutate(body):
            receipt = body["ai_provenance"]["game_scopes"]["free_choice_1"]
            receipt["adopted_value"]["outdoor_game_slots"]["free_choice_1"][
                "shared_objectives"
            ] = "1. 伪造一\n2. 伪造二\n3. 伪造三"
            receipt["adopted_value_hash"] = weekly_plan_content.content_hash(
                receipt["adopted_value"]
            )
            receipt["manual_edited"] = True

        self._tamper_latest_content(forged, mutate)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(forged)

    def test_existing_two_points_preserved_supplemented_and_three_not_overwritten(self) -> None:
        # Direct pure content contract: daily/manual/AI sources all preserve
        # existing 1-2 points verbatim and leave a complete 3-point objective
        # untouched.
        candidate = {
            "source_kind": "ai_supplement",
            "manual_item_id": None,
            "daily_plan_id": None,
            "content_id": None,
            "content_version": None,
            "content_hash": None,
            "section": None,
            "group_id": None,
            "game_id": None,
            "name": FREE_NAME,
            "shared_objectives": "1. 能轮流游戏\n2. 能遵守规则\n3. 能合作游戏",
            "guidance_points": "模型指导",
            "focus_guidance": "模型重点",
            "basis_keys": [],
        }
        for kind in ("daily_plan", "manual"):
            existing = {
                "source_kind": kind,
                "manual_item_id": "m1" if kind == "manual" else None,
                "daily_plan_id": "d1" if kind == "daily_plan" else None,
                "content_id": "c1" if kind == "daily_plan" else None,
                "content_version": 1 if kind == "daily_plan" else None,
                "content_hash": "a" * 64 if kind == "daily_plan" else None,
                "section": "morning_games" if kind == "daily_plan" else None,
                "group_id": "g1" if kind == "daily_plan" else None,
                "game_id": "gm1" if kind == "daily_plan" else None,
                "name": FREE_NAME,
                "shared_objectives": "一、观察。二、尝试。",
                "guidance_points": "教师指导",
                "focus_guidance": "教师重点",
            }
            merged = weekly_plan_content._merge_free_choice_objective(
                existing, candidate
            )
            self.assertEqual(merged["source_kind"], kind)
            self.assertEqual(merged["name"], FREE_NAME)
            self.assertEqual(merged["guidance_points"], "教师指导")
            self.assertEqual(
                merged["shared_objectives"],
                "一、观察。二、尝试。\n3. 能轮流游戏",
            )
            self.assertEqual(
                weekly_plan_content.parse_free_choice_objective_points(
                    merged["shared_objectives"]
                ),
                ["观察。", "尝试。", "能轮流游戏"],
            )

            complete = {
                **existing,
                "shared_objectives": "①观察②尝试③轮流",
            }
            untouched = weekly_plan_content._merge_free_choice_objective(
                complete,
                {**candidate, "shared_objectives": "1. 新一\n2. 新二\n3. 新三"},
            )
            self.assertEqual(
                untouched["shared_objectives"], "①观察②尝试③轮流"
            )

        ai_existing = {
            **candidate,
            "shared_objectives": "①观察②尝试③轮流",
            "guidance_points": "已有指导",
            "focus_guidance": "已有重点",
            "ai_item_id": "old-ai",
            "candidate_id": "old-candidate",
            "input_id": "old-input",
        }
        ai_merged = weekly_plan_content._merge_free_choice_objective(
            ai_existing,
            {**candidate, "shared_objectives": "1. 新一\n2. 新二\n3. 新三"},
        )
        self.assertEqual(ai_merged["shared_objectives"], "①观察②尝试③轮流")
        self.assertEqual(ai_merged["guidance_points"], "已有指导")
        self.assertEqual(ai_merged["focus_guidance"], "已有重点")
        # The fresh candidate takes over the AI identity while the stored
        # objective text stays untouched.
        self.assertNotIn("ai_item_id", ai_merged)


if __name__ == "__main__":
    unittest.main()
