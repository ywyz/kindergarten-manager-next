"""Weekly daily-source evidence: teacher edits and adoption-time edits.

Synthetic local-only regression tests.  They exercise the real save/adoption
services, then validate copied SQLite snapshots and tamper cases for missing,
forged, other-game or identity-changing evidence.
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
    weekly_ai_contracts,
    weekly_ai_service,
    weekly_plan_content,
    weekly_plan_operations,
    weekly_plan_service,
)
from app.local.models import (
    LocalAICandidate,
    LocalDailyPlan,
    LocalDailyPlanContent,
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
COLLECTIVE_NAME = "老狼老狼几点了"
OTHER_GAME_NAME = "切西瓜"
FREE_NAME = "自选搭建"
FOCUS_GAME_NAME = "搭小桥"


class WeeklySourceEvidenceTests(LocalTestCase):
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
                    "theme": "中班语言：树叶",
                    "objectives": "观察",
                    "process": "看一看",
                },
                "morning_games": [
                    {
                        "group_kind": "collective",
                        "games": [
                            {"name": COLLECTIVE_NAME},
                            {"name": OTHER_GAME_NAME},
                        ],
                        "shared_objectives": "听信号",
                        "guidance_points": "注意安全",
                        "focus_guidance": "观察反应",
                    },
                    {
                        "group_kind": "free_choice",
                        "games": [{"name": FREE_NAME}],
                        "shared_objectives": "自主选择",
                        "guidance_points": "教师指导",
                        "focus_guidance": "教师重点",
                    },
                ],
                "post_group_games": [
                    {
                        "context_kind": "area",
                        "area": "积木区",
                        "games": [{"name": FOCUS_GAME_NAME}],
                        "objectives": "合作",
                        "guidance": "协商",
                        "support_strategy": "提供材料",
                    }
                ],
            },
        )
        self.session.commit()
        daily = self.session.scalars(select(LocalDailyPlan)).one()
        self.daily_plan_id = daily.id
        daily_content = self.session.get(
            LocalDailyPlanContent, daily.current_content_id
        )
        groups = daily_content.adopted_content["morning_games"]
        collective_group = next(
            group for group in groups if group["group_kind"] == "collective"
        )
        self.other_game_id = next(
            game["game_id"]
            for game in collective_group["games"]
            if game["name"] == OTHER_GAME_NAME
        )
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

    # -- shared helpers -------------------------------------------------
    def _candidate(self, *, section: str, name: str) -> dict:
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        return next(
            item
            for item in detail["source_candidates"]
            if item["section"] == section
            and item["date"] == DAY.isoformat()
            and item["name"] == name
        )

    @staticmethod
    def _selector(item: dict) -> dict:
        return {
            key: item[key]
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

    def _save(self, patch: dict) -> dict:
        saved = weekly_plan_service.save_draft(
            self.session,
            profile_id=self.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            patch=patch,
        )
        self.version = saved["draft"]["version"]
        return saved

    def _copy_db(self, name: str):
        return self._copy_from(self.runtime.db_path, name)

    def _copy_from(self, source_path, name: str):
        target = self.tmp_root / name
        source = sqlite3.connect(str(source_path))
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

    def _save_receipt(self, path, version: int) -> tuple[dict, dict]:
        connection = sqlite3.connect(str(path))
        connection.row_factory = sqlite3.Row
        try:
            row = connection.execute(
                "SELECT * FROM local_weekly_plan_operations "
                "WHERE weekly_plan_id=? AND action='save' "
                "AND result_draft_version=? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (self.plan_id, version),
            ).fetchone()
        finally:
            connection.close()
        self.assertIsNotNone(row)
        return dict(row), json.loads(row["result_json"])

    def _update_save_receipt(
        self,
        path,
        version: int,
        *,
        result_mutator=None,
        fields: dict | None = None,
    ) -> None:
        row, result = self._save_receipt(path, version)
        if result_mutator is not None:
            result_mutator(result)
        updates = {"result_json": json.dumps(result, ensure_ascii=False)}
        if fields:
            updates.update(fields)
        assignments = ", ".join(f"{key}=?" for key in updates)
        connection = sqlite3.connect(str(path))
        try:
            connection.execute(
                f"UPDATE local_weekly_plan_operations SET {assignments} "
                "WHERE id=?",
                (*updates.values(), row["id"]),
            )
            connection.commit()
        finally:
            connection.close()

    def _override_proof_for(
        self, path, version: int, keys: list[str]
    ) -> str:
        row, _result = self._save_receipt(path, version)
        connection = sqlite3.connect(str(path))
        try:
            previous_hash = connection.execute(
                "SELECT content_hash FROM local_weekly_plan_contents "
                "WHERE weekly_plan_id=? AND version=?",
                (self.plan_id, version - 1),
            ).fetchone()[0]
            draft_hash = connection.execute(
                "SELECT content_hash FROM local_weekly_plan_contents "
                "WHERE weekly_plan_id=? AND version=?",
                (self.plan_id, version),
            ).fetchone()[0]
        finally:
            connection.close()
        return weekly_plan_operations.override_proof(
            profile_id=row["profile_id"],
            plan_id=row["weekly_plan_id"],
            request_id=row["request_id"],
            input_fingerprint=row["input_fingerprint"],
            draft_id=row["result_draft_id"],
            draft_version=row["result_draft_version"],
            previous_hash=previous_hash,
            draft_hash=draft_hash,
            keys=keys,
        )

    def _downgrade_save_receipt_to_v1(self, path, version: int) -> None:
        def mutate(result: dict) -> None:
            result["schema_version"] = 1
            result.pop("override_proof", None)

        self._update_save_receipt(path, version, result_mutator=mutate)

    def _convert_save_receipt_to_v2(
        self, path, version: int, keys: list[str]
    ) -> None:
        proof = self._override_proof_for(path, version, keys)

        def mutate(result: dict) -> None:
            result["schema_version"] = 2
            result["override_proof"] = proof

        self._update_save_receipt(path, version, result_mutator=mutate)

    def _select_all_daily_sources(self) -> None:
        collective = self._selector(
            self._candidate(section="morning_games", name=COLLECTIVE_NAME)
        )
        free = self._selector(
            self._candidate(section="morning_games", name=FREE_NAME)
        )
        focus = self._selector(
            self._candidate(section="post_group_games", name=FOCUS_GAME_NAME)
        )
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": collective,
                    "free_choice_1": free,
                },
                "focus_area": focus,
            }
        )

    def _update_daily_content(self, mutate) -> None:
        daily = self.session.get(LocalDailyPlan, self.daily_plan_id)
        current = daily_plan_service.get_plan(self.session, plan_id=daily.id)
        adopted = copy.deepcopy(current["content"]["adopted_content"])
        mutate(adopted)
        daily_plan_service.save(
            self.session,
            plan_id=daily.id,
            expected_content_version=current["content"]["version"],
            adopted_content=adopted,
        )
        self.session.expire_all()

    def _rename_daily_collective(self, adopted: dict) -> None:
        collective_group = next(
            group
            for group in adopted["morning_games"]
            if group["group_kind"] == "collective"
        )
        next(
            game
            for game in collective_group["games"]
            if game["name"] == COLLECTIVE_NAME
        )["name"] = "更新后的老狼游戏"

    def _claim_games_candidate(
        self, *, game_scope: str | None, output_builder
    ):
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
            game_scope=game_scope,
        )
        self.assertTrue(created)
        claim = ai_task_service.claim_next(
            self.runtime, now=ai_task_service._now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertEqual(claim.payload.get("game_scope"), game_scope)
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(
                self.session, claim, ai_task_service._now()
            )
        )
        candidate_json = output_builder(claim.payload)
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(
                        candidate_json, ensure_ascii=False
                    ),
                },
                ai_task_service._now(),
            )
        )
        return self.session.scalars(
            select(LocalAICandidate).where(
                LocalAICandidate.task_id == claim.task_id
            )
        ).one()

    @staticmethod
    def _source_handle(payload: dict, *, name: str) -> str:
        for day in payload.get("days") or []:
            for group in day.get("morning_games") or []:
                for game in group.get("games") or []:
                    if game.get("name") == name:
                        return game["source_handle"]
            for group in day.get("post_group_games") or []:
                for game in group.get("games") or []:
                    if game.get("name") == name:
                        return game["source_handle"]
        raise AssertionError(f"source handle missing for {name}")

    def _adopt_games_candidate(self, candidate_id: str, edit: dict | None) -> dict:
        selection = {"candidate_id": candidate_id, "target": "games"}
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

    # -- teacher direct-edit evidence -----------------------------------
    def test_teacher_override_multifield_history_and_source_update(self) -> None:
        self._select_all_daily_sources()
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        collective_before = detail["draft"]["content"]["outdoor_game_slots"][
            "collective_1"
        ]
        focus_before = detail["draft"]["content"]["focus_area"]
        self._save(
            {
                "theme": "教师修改主题",
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "name": "教师改名",
                        "shared_objectives": "教师目标",
                        "guidance_points": collective_before["guidance_points"],
                        "focus_guidance": collective_before["focus_guidance"],
                    }
                },
                "focus_area": {
                    "source_kind": "teacher_override",
                    "context_kind": focus_before["context_kind"],
                    "area": "教师调整区域",
                    "name": focus_before["name"],
                    "objectives": focus_before["objectives"],
                    "guidance": "教师指导",
                    "support_strategy": focus_before["support_strategy"],
                },
                "weekly_columns": {"key_week_focus": "教师重点"},
                "deterministic_overrides": {
                    DAY.isoformat(): {
                        "morning_talk_topic": "教师晨谈",
                        "group_activity_theme": "教师活动",
                    }
                },
            }
        )
        self._validate(self._copy_db("teacher-save.db"))
        teacher_v1 = self._copy_db("teacher-save-v1-legacy.db")
        self._downgrade_save_receipt_to_v1(teacher_v1, self.version)
        self._validate(teacher_v1)

        # A subsequent unrelated theme save must still validate.  Keep this
        # just-after-theme-save copy for the tamper negative below.
        self._save({"theme": "后续主题"})
        self._validate(self._copy_db("teacher-theme-save.db"))
        theme_base = self._copy_db("teacher-theme-tamper-base.db")

        # Updating the daily plan appends a new daily version while the weekly
        # draft still references the historical trusted version.
        self._update_daily_content(self._rename_daily_collective)
        self._validate(self._copy_db("teacher-source-updated.db"))

        # Reselecting the game from the new daily version replaces the edit.
        new_candidate = self._candidate(
            section="morning_games", name="更新后的老狼游戏"
        )
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": self._selector(new_candidate)
                }
            }
        )
        self._validate(self._copy_db("teacher-reselected.db"))

        # Missing save evidence for the edited version is refused.
        teacher_only = self._copy_db("teacher-no-receipt-base.db")
        self._validate(teacher_only)
        connection = sqlite3.connect(str(teacher_only))
        try:
            connection.execute(
                "DELETE FROM local_weekly_plan_operations WHERE action='save'"
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(teacher_only)

        # A tampered receipt fingerprint is refused even though the save exists.
        bad_fp = self._copy_db("teacher-bad-fingerprint.db")
        connection = sqlite3.connect(str(bad_fp))
        try:
            connection.execute(
                "UPDATE local_weekly_plan_operations SET input_fingerprint=? "
                "WHERE action='save'",
                ("0" * 64,),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_fp)

        # Tampering display text without a matching save patch is refused.
        bad_text = self._copy_db("teacher-bad-text.db")

        def mutate_text(content):
            content["outdoor_game_slots"]["collective_1"][
                "shared_objectives"
            ] = "无回执的文字"

        self._tamper_latest_content(bad_text, mutate_text)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_text)

        # Changing an identity/game reference on the edited item is refused.
        bad_identity = self._copy_db("teacher-bad-identity.db")

        def mutate_identity(content):
            content["outdoor_game_slots"]["collective_1"][
                "game_id"
            ] = self.other_game_id

        self._tamper_latest_content(bad_identity, mutate_identity)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_identity)

        # Changing only the just-saved theme version's content text must not
        # inherit the older version's evidence.
        self._validate(theme_base)

        def mutate_theme_version(content):
            content["outdoor_game_slots"]["collective_1"][
                "guidance_points"
            ] = "主题保存内伪造"

        self._tamper_latest_content(theme_base, mutate_theme_version)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(theme_base)

    def test_partial_override_and_unrelated_new_manual_inherits(self) -> None:
        free_selector = self._selector(
            self._candidate(section="morning_games", name=FREE_NAME)
        )
        self._save(
            {"outdoor_game_slots": {"free_choice_1": free_selector}}
        )
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        before = detail["draft"]["content"]["outdoor_game_slots"][
            "free_choice_1"
        ]
        # Legal API shape: changed name plus explicit unchanged shared_objectives.
        self._save(
            {
                "outdoor_game_slots": {
                    "free_choice_1": {
                        "source_kind": "teacher_override",
                        "name": "部分改名",
                        "shared_objectives": before["shared_objectives"],
                    }
                }
            }
        )
        self._validate(self._copy_db("partial-override.db"))
        _row, receipt = self._save_receipt(self.runtime.db_path, self.version)
        self.assertEqual(receipt["schema_version"], 2)
        self.assertIn("override_proof", receipt)
        partial_v1 = self._copy_db("partial-override-v1-legacy.db")
        self._downgrade_save_receipt_to_v1(partial_v1, self.version)
        self._validate(partial_v1)

        # Only an unrelated new manual slot is added next.  Its random
        # client_key is not persisted, but the already verified override is
        # unchanged and must inherit without reversing that unrelated input.
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "manual",
                        "manual_item_id": None,
                        "client_key": "manual-unpersisted-after-override",
                        "name": "新增手工游戏",
                        "shared_objectives": "目标",
                        "guidance_points": "指导",
                        "focus_guidance": "重点",
                    }
                }
            }
        )
        self._validate(self._copy_db("new-manual-after-override.db"))

    def test_same_save_lost_client_key_cannot_authorize_changed_source(self) -> None:
        free_selector = self._selector(
            self._candidate(section="morning_games", name=FREE_NAME)
        )
        self._save(
            {"outdoor_game_slots": {"free_choice_1": free_selector}}
        )
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        before = detail["draft"]["content"]["outdoor_game_slots"][
            "free_choice_1"
        ]
        # The same save adds a brand-new manual slot (client_key is lost after
        # server ID assignment) and changes the daily-sourced free choice.
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "manual",
                        "manual_item_id": None,
                        "client_key": "manual-unrecoverable-same-save",
                        "name": "同次手工游戏",
                        "shared_objectives": "目标",
                        "guidance_points": "指导",
                        "focus_guidance": "重点",
                    },
                    "free_choice_1": {
                        "source_kind": "teacher_override",
                        "name": "同次来源改名",
                        "shared_objectives": before["shared_objectives"],
                        "guidance_points": before["guidance_points"],
                        "focus_guidance": before["focus_guidance"],
                    },
                }
            }
        )
        _row, receipt = self._save_receipt(self.runtime.db_path, self.version)
        self.assertEqual(receipt["schema_version"], 2)
        self.assertIn("override_proof", receipt)
        self._validate(self._copy_db("same-save-lost-client-key-v2.db"))
        legacy_v1 = self._copy_db("same-save-lost-client-key-v1.db")
        self._downgrade_save_receipt_to_v1(legacy_v1, self.version)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(legacy_v1)

    def test_lost_name_whitespace_is_not_guessed_from_save(self) -> None:
        free_selector = self._selector(
            self._candidate(section="morning_games", name=FREE_NAME)
        )
        self._save(
            {"outdoor_game_slots": {"free_choice_1": free_selector}}
        )
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        before = detail["draft"]["content"]["outdoor_game_slots"][
            "free_choice_1"
        ]
        self._save(
            {
                "outdoor_game_slots": {
                    "free_choice_1": {
                        "source_kind": "teacher_override",
                        "name": "  带空格名字  ",
                        "shared_objectives": before["shared_objectives"],
                        "guidance_points": before["guidance_points"],
                        "focus_guidance": before["focus_guidance"],
                    }
                }
            }
        )
        _row, receipt = self._save_receipt(self.runtime.db_path, self.version)
        self.assertEqual(receipt["schema_version"], 2)
        self.assertIn("override_proof", receipt)
        self._validate(self._copy_db("name-whitespace-v2.db"))
        # A legacy v1 receipt cannot recover the stripped original whitespace;
        # save existence alone must not authorize the diff.
        legacy_v1 = self._copy_db("lost-name-whitespace-v1.db")
        self._downgrade_save_receipt_to_v1(legacy_v1, self.version)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(legacy_v1)

    def test_override_confirm_daily_follow_inherits(self) -> None:
        free_selector = self._selector(
            self._candidate(section="morning_games", name=FREE_NAME)
        )
        self._save(
            {"outdoor_game_slots": {"free_choice_1": free_selector}}
        )
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        before = detail["draft"]["content"]["outdoor_game_slots"][
            "free_choice_1"
        ]
        self._save(
            {
                "outdoor_game_slots": {
                    "free_choice_1": {
                        "source_kind": "teacher_override",
                        "name": "确认前覆盖",
                        "shared_objectives": before["shared_objectives"],
                        "guidance_points": before["guidance_points"],
                        "focus_guidance": before["focus_guidance"],
                    }
                }
            }
        )
        saved_version = self.version

        def mutate_daily(adopted: dict) -> None:
            adopted["morning_talk"] = {
                "topic": "确认日更晨谈",
                "questions": "问题",
            }

        self._update_daily_content(mutate_daily)
        preview = weekly_plan_service.confirmation_preview(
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
            context_token=preview["preview_token"],
            ack_missing=True,
            ack_stale=True,
        )
        self.session.expire_all()
        versions = self.session.scalars(
            select(LocalWeeklyPlanContent.version).where(
                LocalWeeklyPlanContent.weekly_plan_id == self.plan_id
            )
        ).all()
        self.assertGreater(max(versions), saved_version)
        self._validate(self._copy_db("override-confirm-daily-follow.db"))

    def test_free_choice_objective_origin_only_rejects_late_tamper(self) -> None:
        def clear_free_choice_objective(adopted: dict) -> None:
            group = next(
                group
                for group in adopted["morning_games"]
                if group["group_kind"] == "free_choice"
            )
            group["shared_objectives"] = ""

        self._update_daily_content(clear_free_choice_objective)
        free_selector = self._selector(
            self._candidate(section="morning_games", name=FREE_NAME)
        )
        self._save(
            {"outdoor_game_slots": {"free_choice_1": free_selector}}
        )
        candidate = self._claim_games_candidate(
            game_scope="free_choice_1",
            output_builder=lambda payload: {
                "outdoor_game_slots": {
                    "collective_1": None,
                    "collective_2": None,
                    "free_choice_1": {
                        "kind": "ai_supplement",
                        "name": FREE_NAME,
                        "shared_objectives": (
                            "1. 能选择路线\n2. 能控制速度\n3. 能和同伴轮流"
                        ),
                        "guidance_points": "模型指导",
                        "focus_guidance": "模型重点",
                        "basis_handles": [],
                    },
                },
                "focus_area": None,
            },
        )
        self._adopt_games_candidate(candidate.id, None)
        self.assertEqual(self.version, 3)
        self._validate(self._copy_db("free-choice-objective-origin.db"))

        while self.version < 20:
            self._save({"theme": f"主题{self.version}"})
        self._validate(self._copy_db("free-choice-objective-theme20.db"))

        bad = self._copy_db("free-choice-objective-theme20-tamper.db")

        def mutate_late_objective(body: dict) -> None:
            body["outdoor_game_slots"]["free_choice_1"][
                "shared_objectives"
            ] = "1. 伪造一\n2. 伪造二\n3. 伪造三"
            body["ai_provenance"]["game_scopes"]["free_choice_1"][
                "manual_edited"
            ] = True

        self._tamper_latest_content(bad, mutate_late_objective)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad)

    def test_removed_scoped_provenance_not_covered_by_older_full_adoption(
        self,
    ) -> None:
        full = self._claim_games_candidate(
            game_scope=None,
            output_builder=lambda payload: {
                "outdoor_game_slots": {
                    "collective_1": {
                        "kind": "source",
                        "source_handle": self._source_handle(
                            payload, name=COLLECTIVE_NAME
                        ),
                    },
                    "collective_2": None,
                    "free_choice_1": None,
                },
                "focus_area": None,
            },
        )
        self._adopt_games_candidate(
            full.id,
            {
                "outdoor_game_slots": {
                    "collective_1": {"name": "完整采用改名"}
                }
            },
        )
        scoped = self._claim_games_candidate(
            game_scope="focus_area",
            output_builder=lambda payload: {
                "outdoor_game_slots": {
                    "collective_1": None,
                    "collective_2": None,
                    "free_choice_1": None,
                },
                "focus_area": {
                    "kind": "source",
                    "source_handle": self._source_handle(
                        payload, name=FOCUS_GAME_NAME
                    ),
                },
            },
        )
        self._adopt_games_candidate(
            scoped.id,
            {"focus_area": {"guidance": "后续重点采用"}},
        )
        self._save({"theme": "两次采用后主题"})
        self._validate(self._copy_db("full-then-scoped.db"))

        bad = self._copy_db("full-then-scoped-removed.db")

        def mutate_remove_scoped(body: dict) -> None:
            body["ai_provenance"].pop("game_scopes", None)

        self._tamper_latest_content(bad, mutate_remove_scoped)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad)

    # -- adoption-time candidate edit evidence --------------------------
    def test_v2_save_receipt_proof_validation_and_tamper_rejections(self) -> None:
        collective_selector = self._selector(
            self._candidate(section="morning_games", name=COLLECTIVE_NAME)
        )
        free_selector = self._selector(
            self._candidate(section="morning_games", name=FREE_NAME)
        )
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": collective_selector,
                    "free_choice_1": free_selector,
                }
            }
        )
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        before = detail["draft"]["content"]["outdoor_game_slots"][
            "collective_1"
        ]
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "name": "证明覆盖改名",
                        "shared_objectives": before["shared_objectives"],
                    }
                }
            }
        )
        override_version = self.version
        base = self._copy_db("v2-valid.db")
        _row, result = self._save_receipt(base, override_version)
        self.assertEqual(result["schema_version"], 2)
        self.assertRegex(result["override_proof"], r"^[0-9a-f]{64}$")
        self._validate(base)

        self._save({"theme": "证明后主题"})
        theme_version = self.version
        _row, theme_result = self._save_receipt(
            self.runtime.db_path, theme_version
        )
        self.assertEqual(theme_result["schema_version"], 1)
        self.assertNotIn("override_proof", theme_result)

        bad_digest = self._copy_from(base, "v2-bad-digest.db")
        self._update_save_receipt(
            bad_digest,
            override_version,
            result_mutator=lambda receipt: receipt.__setitem__(
                "override_proof", "0" * 64
            ),
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_digest)

        bad_identity = self._copy_from(base, "v2-bad-identity.db")
        self._update_save_receipt(
            bad_identity,
            override_version,
            fields={"request_id": str(uuid.uuid4())},
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_identity)

        non_save = self._copy_from(base, "v2-non-save.db")
        self._update_save_receipt(
            non_save,
            override_version,
            fields={"action": "refresh"},
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(non_save)

        bad_keys = self._copy_from(base, "v2-bad-keys.db")
        wrong_proof = self._override_proof_for(
            bad_keys, override_version, ["collective_2"]
        )
        self._update_save_receipt(
            bad_keys,
            override_version,
            result_mutator=lambda receipt: receipt.__setitem__(
                "override_proof", wrong_proof
            ),
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_keys)

        for name, mutator in (
            ("bool-version", lambda r: r.__setitem__("schema_version", True)),
            ("missing-proof", lambda r: r.pop("override_proof", None)),
            (
                "v1-with-proof",
                lambda r: r.__setitem__("schema_version", 1),
            ),
        ):
            tampered = self._copy_from(base, f"v2-{name}.db")
            self._update_save_receipt(
                tampered, override_version, result_mutator=mutator
            )
            with self.assertRaises(backup_validate.BackupValidationError):
                self._validate(tampered)

        no_change = self._copy_db("v2-no-change.db")
        self._convert_save_receipt_to_v2(
            no_change, theme_version, ["collective_1"]
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(no_change)

        swap = self._copy_db("v2-swapped-receipt.db")
        _r3, result_v3 = self._save_receipt(swap, override_version)
        _r4, result_v4 = self._save_receipt(swap, theme_version)

        def swap_result(receipt: dict) -> None:
            receipt.clear()
            receipt.update(result_v4)

        self._update_save_receipt(
            swap,
            override_version,
            result_mutator=swap_result,
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(swap)

        extra_slot = self._copy_from(base, "v2-uncovered-slot.db")

        def mutate_extra_slot(body: dict) -> None:
            body["outdoor_game_slots"]["free_choice_1"][
                "shared_objectives"
            ] = "未覆盖槽位篡改"

        self._tamper_latest_content(extra_slot, mutate_extra_slot)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(extra_slot)

    def test_v2_override_does_not_skip_adoption_provenance_validation(
        self,
    ) -> None:
        candidate = self._claim_games_candidate(
            game_scope=None,
            output_builder=lambda payload: {
                "outdoor_game_slots": {
                    "collective_1": {
                        "kind": "source",
                        "source_handle": self._source_handle(
                            payload, name=COLLECTIVE_NAME
                        ),
                    },
                    "collective_2": None,
                    "free_choice_1": None,
                },
                "focus_area": None,
            },
        )
        self._adopt_games_candidate(
            candidate.id,
            {
                "outdoor_game_slots": {
                    "collective_1": {"name": "全量采用改名"}
                }
            },
        )
        detail = weekly_plan_service.get_detail(
            self.session,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
        )
        before = detail["draft"]["content"]["outdoor_game_slots"][
            "collective_1"
        ]
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "name": "再次覆盖",
                        "shared_objectives": before["shared_objectives"],
                    }
                }
            }
        )
        _row, receipt = self._save_receipt(self.runtime.db_path, self.version)
        self.assertEqual(receipt["schema_version"], 2)
        self._validate(self._copy_db("v2-after-adoption.db"))

        tampered = self._copy_db("v2-after-adoption-no-provenance.db")

        def remove_games_provenance(body: dict) -> None:
            body["ai_provenance"]["games"] = None

        self._tamper_latest_content(tampered, remove_games_provenance)
        proof = self._override_proof_for(
            tampered, self.version, ["collective_1"]
        )
        self._update_save_receipt(
            tampered,
            self.version,
            result_mutator=lambda payload: payload.__setitem__(
                "override_proof", proof
            ),
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(tampered)

    def test_scoped_adoption_candidate_edit_and_tamper_rejection(self) -> None:
        candidate = self._claim_games_candidate(
            game_scope="collective_1",
            output_builder=lambda payload: {
                "outdoor_game_slots": {
                    "collective_1": {
                        "kind": "source",
                        "source_handle": self._source_handle(
                            payload, name=COLLECTIVE_NAME
                        ),
                    },
                    "collective_2": None,
                    "free_choice_1": None,
                },
                "focus_area": None,
            },
        )
        adopted = self._adopt_games_candidate(
            candidate.id,
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "name": "采用时改名",
                        "guidance_points": "采用时指导",
                    }
                }
            },
        )
        content = self.session.get(
            LocalWeeklyPlanContent, adopted["draft"]["id"]
        )
        slot = content.content_json["outdoor_game_slots"]["collective_1"]
        self.assertEqual(slot["source_kind"], "daily_plan")
        self.assertEqual(slot["name"], "采用时改名")
        self._validate(self._copy_db("adopt-scoped-edit.db"))

        # Missing adoption event row is refused.
        missing_adoption = self._copy_db("adopt-missing-row.db")
        connection = sqlite3.connect(str(missing_adoption))
        try:
            connection.execute(
                "DELETE FROM local_weekly_plan_ai_adoption"
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(missing_adoption)

        # Tampered before-hash is refused.
        bad_hash = self._copy_db("adopt-bad-hash.db")
        connection = sqlite3.connect(str(bad_hash))
        try:
            connection.execute(
                "UPDATE local_weekly_plan_ai_adoption SET before_hash=?",
                ("0" * 64,),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_hash)

        # Tampered provenance adopted_value is refused by reconstruction.
        bad_provenance = self._copy_db("adopt-bad-provenance.db")

        def mutate_provenance(body):
            scoped = body["ai_provenance"]["game_scopes"]["collective_1"]
            scoped["adopted_value"]["outdoor_game_slots"]["collective_1"][
                "name"
            ] = "伪造采用值"
            scoped["adopted_value_hash"] = weekly_plan_content.content_hash(
                scoped["adopted_value"]
            )
            scoped["manual_edited"] = True

        self._tamper_latest_content(bad_provenance, mutate_provenance)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_provenance)

        # Changing another game's identity on the adopted slot is refused.
        other_game = self._copy_db("adopt-other-game.db")

        def mutate_identity(body):
            body["outdoor_game_slots"]["collective_1"][
                "game_id"
            ] = self.other_game_id

        self._tamper_latest_content(other_game, mutate_identity)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(other_game)

    def test_full_adoption_candidate_edit_positive_and_identity_reject(self) -> None:
        candidate = self._claim_games_candidate(
            game_scope=None,
            output_builder=lambda payload: {
                "outdoor_game_slots": {
                    "collective_1": {
                        "kind": "source",
                        "source_handle": self._source_handle(
                            payload, name=COLLECTIVE_NAME
                        ),
                    },
                    "collective_2": None,
                    "free_choice_1": None,
                },
                "focus_area": None,
            },
        )
        adopted = self._adopt_games_candidate(
            candidate.id,
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "name": "全量采用改名",
                        "shared_objectives": "全量采用目标",
                    }
                }
            },
        )
        content = self.session.get(
            LocalWeeklyPlanContent, adopted["draft"]["id"]
        )
        provenance = content.content_json["ai_provenance"]["games"]
        self.assertTrue(provenance["manual_edited"])
        self.assertEqual(
            provenance["adopted_value"]["outdoor_game_slots"][
                "collective_1"
            ]["name"],
            COLLECTIVE_NAME,
        )
        self._validate(self._copy_db("adopt-full-edit.db"))

        bad_identity = self._copy_db("adopt-full-bad-identity.db")

        def mutate_identity(body):
            body["outdoor_game_slots"]["collective_1"][
                "game_id"
            ] = self.other_game_id

        self._tamper_latest_content(bad_identity, mutate_identity)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_identity)

        bad_origin = self._copy_db("adopt-full-bad-origin.db")

        def mutate_origin(body):
            provenance = body["ai_provenance"]["games"]
            provenance["adopted_value"]["outdoor_game_slots"][
                "collective_1"
            ]["name"] = "伪造原点"
            provenance["adopted_value_hash"] = (
                weekly_plan_content.content_hash(provenance["adopted_value"])
            )

        self._tamper_latest_content(bad_origin, mutate_origin)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_origin)

    def test_scoped_focus_adoption_edit_and_context_identity_reject(self) -> None:
        candidate = self._claim_games_candidate(
            game_scope="focus_area",
            output_builder=lambda payload: {
                "outdoor_game_slots": {
                    "collective_1": None,
                    "collective_2": None,
                    "free_choice_1": None,
                },
                "focus_area": {
                    "kind": "source",
                    "source_handle": self._source_handle(
                        payload, name=FOCUS_GAME_NAME
                    ),
                },
            },
        )
        self._adopt_games_candidate(
            candidate.id,
            {"focus_area": {"guidance": "采用时重点指导"}},
        )
        self._validate(self._copy_db("adopt-scoped-focus-edit.db"))

        # context_kind is not an editable candidate field and must not change.
        bad_context = self._copy_db("adopt-focus-bad-context.db")

        def mutate_context(body):
            body["focus_area"]["context_kind"] = "outdoor"

        self._tamper_latest_content(bad_context, mutate_context)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate(bad_context)


class WeeklyDiagnosticAttributeTests(unittest.TestCase):
    def test_selected_path_diagnostic_has_only_safe_fields(self) -> None:
        marker = "SENSITIVE-RAW-MARKER"
        inner = weekly_ai_contracts.WeeklyAIContractError(
            marker, field_path="dependencies.selected"
        )
        outer = RuntimeError("wrapper")
        outer.__cause__ = inner
        error = backup_validate._weekly_input_validation_error(
            outer,
            task_type="weekly_environment_setup",
            draft_version=4,
        )
        self.assertEqual(error.code, "BACKUP_DB_LOGICAL_INVALID")
        self.assertEqual(
            error.weekly_diagnostic,
            {
                "task_type": "weekly_environment_setup",
                "draft_version": 4,
                "field_path": "dependencies.selected",
            },
        )
        self.assertNotIn(marker, str(error))
        self.assertNotIn(marker, repr(vars(error)))

    def test_other_path_has_no_selected_diagnostic(self) -> None:
        inner = weekly_ai_contracts.WeeklyAIContractError(
            "bad", field_path="dependencies"
        )
        error = backup_validate._weekly_input_validation_error(
            inner,
            task_type="weekly_materials_generate",
            draft_version=2,
        )
        self.assertEqual(error.code, "BACKUP_DB_LOGICAL_INVALID")
        self.assertFalse(hasattr(error, "weekly_diagnostic"))


class WeeklyTransitionHelperTests(unittest.TestCase):
    @staticmethod
    def _content(*, revision: str, edited: bool = False) -> dict:
        return {
            "schema_version": 2,
            "theme": "主题",
            "calendar_basis": {"calendar_revision_id": revision},
            "deterministic": [
                {
                    "date": "2027-01-04",
                    "override": {
                        "morning_talk_topic": None,
                        "group_activity_theme": None,
                    },
                }
            ],
            "outdoor_game_slots": {"collective_1": None},
            "focus_area": None,
            "weekly_columns": {"key_week_focus": ""},
            "materials": None,
            "ai_provenance": {
                "games": {
                    "manual_edited": edited,
                    "adopted_draft_id": "d2",
                }
            },
            "materials_provenance": None,
            "source_manifest": {
                "profile_id": "p1",
                "class_id": "c1",
                "term_id": "t1",
                "week_anchor_date": "2027-01-04",
                "week_number": 1,
                "header": {},
                "sources": [],
            },
        }

    def test_calendar_repair_transition_recognized_without_save_receipt(self) -> None:
        plan = {"id": "plan1", "term_id": "t1", "profile_id": "p1"}
        previous = {
            "version": 3,
            "id": "d3",
            "content": self._content(revision="rev1"),
        }
        record = {
            "version": 4,
            "id": "d4",
            "content": self._content(revision="rev2", edited=True),
        }
        history = {
            "calendar_revisions": {
                "rev1": ("t1", 1),
                "rev2": ("t1", 2),
            }
        }
        self.assertTrue(
            backup_validate._weekly_transition_is_calendar_repair(
                history, plan, previous, record
            )
        )
        self.assertTrue(
            backup_validate._weekly_transition_recognized_for_inheritance(
                history, plan, record, previous
            )
        )

    def test_optional_null_and_empty_are_normalized_without_patch_guessing(self) -> None:
        slot = {
            "source_kind": "daily_plan",
            "manual_item_id": None,
            "daily_plan_id": "d1",
            "content_id": "c1",
            "content_version": 1,
            "content_hash": "a" * 64,
            "section": "morning_games",
            "group_id": "g1",
            "game_id": "gm1",
            "name": "旧",
            "shared_objectives": "",
            "guidance_points": "",
            "focus_guidance": "",
        }
        daily_item = copy.deepcopy(slot)
        daily_item["shared_objectives"] = None
        daily_item["guidance_points"] = None
        daily_item["focus_guidance"] = None
        self.assertEqual(
            backup_validate._weekly_diff_daily_item(
                slot, daily_item, focus=False
            ),
            set(),
        )
        current = copy.deepcopy(slot)
        current["name"] = "新"
        variants = backup_validate._weekly_override_text_variants(
            slot,
            current,
            backup_validate._WEEKLY_SLOT_TEXT_FIELDS,
        )
        self.assertTrue(variants)
        for body in variants:
            for value in body.values():
                self.assertIsNotNone(value)

    def test_save_patch_generator_is_bounded_and_ui_first(self) -> None:
        previous_slot = {
            "source_kind": "daily_plan",
            "manual_item_id": None,
            "daily_plan_id": "d1",
            "content_id": "c1",
            "content_version": 1,
            "content_hash": "a" * 64,
            "section": "morning_games",
            "group_id": "g1",
            "game_id": "gm1",
            "name": "旧",
            "shared_objectives": "旧目标",
            "guidance_points": "旧指导",
            "focus_guidance": "旧重点",
        }
        previous = {
            "theme": "旧主题",
            "materials": None,
            "deterministic": [
                {
                    "date": "2026-09-07",
                    "override": {
                        "morning_talk_topic": None,
                        "group_activity_theme": None,
                    },
                }
            ],
            "outdoor_game_slots": {
                "collective_1": previous_slot,
                "collective_2": copy.deepcopy(previous_slot),
                "free_choice_1": copy.deepcopy(previous_slot),
            },
            "focus_area": None,
            "weekly_columns": {
                "key_week_focus": "",
                "environment_setup": "",
                "habit_culture": "",
                "home_cooperation": "",
            },
        }
        current = copy.deepcopy(previous)
        current["theme"] = "新主题"
        for key in ("collective_1", "collective_2", "free_choice_1"):
            current["outdoor_game_slots"][key]["name"] = f"新{key}"
        patches = list(
            backup_validate._weekly_iter_save_patches(
                previous, current, limit=7
            )
        )
        self.assertEqual(len(patches), 7)
        ui_full = patches[0]["outdoor_game_slots"]["collective_1"]
        self.assertEqual(
            set(ui_full),
            {
                "source_kind",
                "name",
                "shared_objectives",
                "guidance_points",
                "focus_guidance",
            },
        )
        minimal = patches[1]["outdoor_game_slots"]["collective_1"]
        self.assertEqual(
            set(minimal), {"source_kind", "name"}
        )


if __name__ == "__main__":
    unittest.main()
