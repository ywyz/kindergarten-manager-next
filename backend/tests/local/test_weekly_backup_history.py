"""Regression coverage for weekly daily-source edits and backup history.

This module exercises only ordinary local service entry points against
synthetic temporary archives.  It never contacts a provider or a real data
root.  It complements ``test_weekly_free_choice_backup_regression.py`` without
inheriting its test methods:

1. Daily free-choice objectives with 0/1/2/3 existing points, scoped objective
   repair (including a legacy one-point result), pending environment/material
   tasks paused/cancelled before any execution, and a subsequent draft save
   must remain backup-valid without overwriting an existing three-point goal.
2. Real ``save_draft`` teacher overrides of daily-sourced game names/objectives
   and a composite focus-area edit, later saves, and reselecting the original
   daily source must all validate with zero AI rows.
3. A daily-source game candidate edited by the teacher before adoption must
   retain its daily identity, edited text and reconstructable provenance.
4. Forged adoption evidence, tampered daily-source references and tampered AI
   input payloads/dependencies must still be refused even when content and
   dependency digests are recomputed.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import unittest
import uuid
from datetime import date
from types import SimpleNamespace

from sqlalchemy import select

from app.local import (
    ai_config_service,
    ai_task_service,
    backup_validate,
    daily_plan_service,
    profile_service,
    weekly_ai_adoption,
    weekly_ai_inputs,
    weekly_ai_service,
    weekly_plan_content,
    weekly_plan_service,
)
from app.local.models import (
    LocalAICandidate,
    LocalAIExecution,
    LocalAIInput,
    LocalAIOperation,
    LocalAITask,
    LocalProfile,
    LocalSettings,
    LocalTerm,
    LocalWeeklyPlanAIAdoption,
    LocalWeeklyPlanContent,
)
from app.local.normalize import normalize_initialization
from app.local.weekly_plan_tokens import scope_hash
from tests.local.support import LocalTestCase

ANCHOR = date(2026, 9, 7)
DAY = date(2026, 9, 8)
SESSION_SCOPE = scope_hash("scope")
FREE_NAME = "自选骑行闯关"
COLLECTIVE_NAME = "老狼老狼几点了"
FOCUS_NAME = "搭小桥"

SELECTOR_KEYS = (
    "source_kind",
    "daily_plan_id",
    "content_id",
    "content_version",
    "content_hash",
    "section",
    "group_id",
    "game_id",
)


def _daily_adopted_content(*, free_choice_objective: str) -> dict:
    return {
        "morning_talk": {"topic": "秋天"},
        "group_activity": {
            "theme": "树叶",
            "objectives": "观察",
            "process": "看一看",
        },
        "morning_games": [
            {
                "group_kind": "collective",
                "games": [{"name": COLLECTIVE_NAME}],
                "shared_objectives": "听信号",
                "guidance_points": "注意安全",
                "focus_guidance": "观察反应",
            },
            {
                "group_kind": "free_choice",
                "games": [{"name": FREE_NAME}],
                "shared_objectives": free_choice_objective,
                "guidance_points": "教师自选指导",
                "focus_guidance": "教师自选重点",
            },
        ],
        "post_group_games": [
            {
                "context_kind": "area",
                "area": "积木区",
                "games": [{"name": FOCUS_NAME}],
                "objectives": "合作",
                "guidance": "协商",
                "support_strategy": "提供材料",
            }
        ],
    }


class WeeklyBackupHistoryTests(LocalTestCase):
    def _boot_case(self, *, free_choice_objective: str = "", configure_ai: bool = True) -> SimpleNamespace:
        uid = uuid.uuid4().hex[:12]
        runtime = self.make_runtime(
            data_dir=self.tmp_root / f"case-{uid}" / "data",
            credential_root=self.tmp_root / f"case-{uid}" / "credentials",
        )
        runtime.launch_id = str(uuid.uuid4())
        session = runtime.session()
        self.addCleanup(session.close)
        profile_service.initialize(
            session,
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
        session.commit()
        profile = session.scalars(select(LocalProfile)).one()
        term = session.scalars(select(LocalTerm)).one()
        settings = session.get(LocalSettings, "singleton")
        if configure_ai:
            ai_config_service.patch_config(
                session,
                expected_ai_config_version=0,
                base_url="https://api.example.com/v1",
                model="test-model",
                secret="test-secret",
                secret_provided=True,
                request_id=str(uuid.uuid4()),
                credential_root=runtime.credential_root,
            )
            session.commit()
        daily_plan_service.create_or_open(
            session,
            plan_date=DAY,
            raw_lesson_plan=None,
            adopted_content=_daily_adopted_content(
                free_choice_objective=free_choice_objective
            ),
        )
        session.commit()
        preview = weekly_plan_service.create_preview(
            session,
            runtime=runtime,
            profile_id=profile.id,
            launch_id=runtime.launch_id,
            session_scope_hash=SESSION_SCOPE,
            term_id=term.id,
            week_anchor_date=ANCHOR,
        )
        result, created = weekly_plan_service.create_or_open(
            session,
            runtime=runtime,
            profile_id=profile.id,
            launch_id=runtime.launch_id,
            session_scope_hash=SESSION_SCOPE,
            request_id=str(uuid.uuid4()),
            term_id=term.id,
            week_anchor_date=ANCHOR,
            expected_config_version=settings.config_version,
            context_token=preview["create_token"],
        )
        self.assertTrue(created)
        session.commit()
        return SimpleNamespace(
            runtime=runtime,
            session=session,
            profile=profile,
            term=term,
            settings=settings,
            plan_id=result["weekly_plan_id"],
            version=result["draft"]["version"],
        )

    def _save(self, case: SimpleNamespace, patch: dict) -> dict:
        saved = weekly_plan_service.save_draft(
            case.session,
            profile_id=case.profile.id,
            request_id=str(uuid.uuid4()),
            plan_id=case.plan_id,
            expected_draft_version=case.version,
            patch=patch,
        )
        case.version = saved["draft"]["version"]
        case.session.expire_all()
        return saved

    def _current_content(self, case: SimpleNamespace) -> dict:
        case.session.expire_all()
        row = case.session.scalars(
            select(LocalWeeklyPlanContent)
            .where(LocalWeeklyPlanContent.weekly_plan_id == case.plan_id)
            .order_by(
                LocalWeeklyPlanContent.version.desc(),
                LocalWeeklyPlanContent.id.desc(),
            )
        ).first()
        self.assertIsNotNone(row)
        return copy.deepcopy(row.content_json)

    def _source_selector(
        self,
        case: SimpleNamespace,
        *,
        category: str,
        section: str,
    ) -> dict:
        case.session.expire_all()
        detail = weekly_plan_service.get_detail(
            case.session, profile_id=case.profile.id, plan_id=case.plan_id
        )
        matches = [
            item
            for item in detail["source_candidates"]
            if item["date"] == DAY.isoformat()
            and item["category"] == category
            and item["section"] == section
        ]
        self.assertEqual(len(matches), 1, matches)
        return {key: matches[0][key] for key in SELECTOR_KEYS}

    def _adopt_scoped_free_choice(
        self,
        case: SimpleNamespace,
        *,
        objective: str,
        edit: dict | None = None,
    ) -> dict:
        result, created = weekly_ai_service.create_weekly_tasks(
            case.session,
            runtime=case.runtime,
            profile_id=case.profile.id,
            plan_id=case.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=case.version,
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
            case.runtime, now=ai_task_service._now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertEqual(claim.payload.get("game_scope"), "free_choice_1")
        self.assertEqual(
            claim.payload["existing_free_choice"]["name"], FREE_NAME
        )
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(
                case.session, claim, ai_task_service._now()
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
                case.session,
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
        case.session.expire_all()
        candidate = case.session.scalars(
            select(LocalAICandidate).where(
                LocalAICandidate.task_id == claim.task_id
            )
        ).one()
        selection: dict = {"candidate_id": candidate.id, "target": "games"}
        if edit is not None:
            selection["edit"] = edit
        preview = weekly_ai_adoption.preview_adoption(
            case.session,
            runtime=case.runtime,
            profile_id=case.profile.id,
            plan_id=case.plan_id,
            expected_draft_version=case.version,
            selections=[selection],
            launch_id=case.runtime.launch_id,
            session_scope_hash=SESSION_SCOPE,
        )
        adopted = weekly_ai_adoption.adopt(
            case.session,
            runtime=case.runtime,
            profile_id=case.profile.id,
            plan_id=case.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=case.version,
            preview_token=preview["preview_token"],
            launch_id=case.runtime.launch_id,
            session_scope_hash=SESSION_SCOPE,
        )
        case.version = adopted["draft"]["version"]
        case.session.expire_all()
        return adopted

    def _create_task(
        self,
        case: SimpleNamespace,
        *,
        task_type: str,
        target: str,
        operation_kind: str,
    ) -> str:
        result, created = weekly_ai_service.create_weekly_tasks(
            case.session,
            runtime=case.runtime,
            profile_id=case.profile.id,
            plan_id=case.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=case.version,
            operation_kind=operation_kind,
            task_specs=[
                weekly_ai_service.WeeklyTaskSpec(task_type, target)
            ],
        )
        self.assertTrue(created)
        case.session.expire_all()
        return result["tasks"][0]["task_id"]

    def _ai_row_counts(self, case: SimpleNamespace) -> dict[str, int]:
        case.session.expire_all()
        return {
            "tasks": case.session.query(LocalAITask).count(),
            "candidates": case.session.query(LocalAICandidate).count(),
            "inputs": case.session.query(LocalAIInput).count(),
            "executions": case.session.query(LocalAIExecution).count(),
            "adoptions": case.session.query(LocalWeeklyPlanAIAdoption).count(),
            "operations": case.session.query(LocalAIOperation).count(),
        }

    def _copy_db(self, case: SimpleNamespace) -> "Path":
        case.session.commit()
        target = self.tmp_root / f"snapshot-{uuid.uuid4().hex}.db"
        source = sqlite3.connect(str(case.runtime.db_path))
        dest = sqlite3.connect(str(target))
        try:
            source.backup(dest)
        finally:
            dest.close()
            source.close()
        return target

    def _validate_path(self, path) -> dict:
        scratch = self.tmp_root / f"scratch-{uuid.uuid4().hex}"
        scratch.mkdir(parents=True, exist_ok=True)
        return backup_validate.validate_database(
            path,
            migrate_old=False,
            require_current=True,
            scratch_dir=scratch,
        )

    def _validate(self, case: SimpleNamespace) -> dict:
        return self._validate_path(self._copy_db(case))

    def _mutate_latest_content(self, path, mutate) -> None:
        connection = sqlite3.connect(str(path))
        try:
            row = connection.execute(
                "SELECT id, content_json FROM local_weekly_plan_contents "
                "ORDER BY version DESC, id DESC LIMIT 1"
            ).fetchone()
            self.assertIsNotNone(row)
            content = json.loads(row[1])
            mutate(content)
            content = weekly_plan_content.validate_content(content)
            connection.execute(
                "UPDATE local_weekly_plan_contents SET content_json=?, "
                "content_hash=? WHERE id=?",
                (
                    json.dumps(content, ensure_ascii=False),
                    weekly_plan_content.content_hash(content),
                    row[0],
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def _mutate_input(
        self,
        path,
        *,
        task_type: str,
        mutate_dependencies=None,
        mutate_payload=None,
        recompute_dependency_hash: bool = False,
    ) -> None:
        connection = sqlite3.connect(str(path))
        try:
            row = connection.execute(
                "SELECT i.id, i.dependencies_json, i.payload_json "
                "FROM local_ai_inputs i JOIN local_ai_tasks t "
                "ON t.input_id = i.id "
                "WHERE t.task_type = ? AND t.source_kind = 'weekly_plan' "
                "ORDER BY t.created_at DESC, t.id DESC LIMIT 1",
                (task_type,),
            ).fetchone()
            self.assertIsNotNone(row)
            dependencies = (
                json.loads(row[1]) if isinstance(row[1], str) else dict(row[1])
            )
            payload = (
                json.loads(row[2]) if isinstance(row[2], str) else dict(row[2])
            )
            if mutate_dependencies is not None:
                mutate_dependencies(dependencies)
            if mutate_payload is not None:
                mutate_payload(payload)
            updates = ["dependencies_json=?", "payload_json=?"]
            params: list = [
                json.dumps(dependencies, ensure_ascii=False),
                json.dumps(payload, ensure_ascii=False),
            ]
            if recompute_dependency_hash:
                updates.append("dependency_hash=?")
                params.append(weekly_ai_inputs.dependency_hash(dependencies))
            params.append(row[0])
            connection.execute(
                f"UPDATE local_ai_inputs SET {', '.join(updates)} WHERE id=?",
                tuple(params),
            )
            connection.commit()
        finally:
            connection.close()

    def test_daily_free_choice_repair_legacy_paused_tasks_and_advance_validate(self) -> None:
        cases = (
            (
                "zero-to-three",
                "",
                "能自行选择骑行路线；能控制速度绕过障碍；能与同伴轮流游戏",
                None,
                3,
                None,
            ),
            (
                "one-to-three",
                "1. 能沿路线骑行",
                "能沿路线骑行；能绕过障碍；能轮流游戏",
                None,
                3,
                "1. 能沿路线骑行",
            ),
            (
                "two-to-three",
                "一、观察。二、尝试。",
                "①观察②尝试③轮流",
                None,
                3,
                "一、观察。二、尝试。",
            ),
            (
                "three-not-overwritten",
                "1. 保持一\n2. 保持二\n3. 保持三",
                "1. 不同一\n2. 不同二\n3. 不同三",
                None,
                3,
                None,
            ),
            (
                "legacy-one-point-from-empty",
                "",
                "能自行选择骑行路线；能控制速度绕过障碍；能与同伴轮流游戏",
                {"outdoor_game_slots": {"free_choice_1": {"shared_objectives": "能按自己的路线骑行"}}},
                1,
                None,
            ),
            (
                "legacy-one-point-with-one-existing",
                "1. 能沿路线骑行",
                "能沿路线骑行；能绕过障碍；能轮流游戏",
                {"outdoor_game_slots": {"free_choice_1": {"shared_objectives": "1. 能绕过障碍"}}},
                2,
                "1. 能沿路线骑行",
            ),
        )
        for label, initial, candidate_objective, edit, point_count, prefix in cases:
            with self.subTest(case=label):
                case = self._boot_case(free_choice_objective=initial)
                selector = self._source_selector(
                    case, category="free_choice", section="morning_games"
                )
                self._save(
                    case,
                    {"outdoor_game_slots": {"free_choice_1": selector}},
                )
                before = self._current_content(case)
                before_slot = before["outdoor_game_slots"]["free_choice_1"]
                self.assertEqual(before_slot["source_kind"], "daily_plan")
                identity = {
                    key: before_slot[key]
                    for key in (
                        "daily_plan_id",
                        "content_id",
                        "content_version",
                        "content_hash",
                        "section",
                        "group_id",
                        "game_id",
                    )
                }
                self._adopt_scoped_free_choice(
                    case, objective=candidate_objective, edit=edit
                )
                after = self._current_content(case)
                slot = after["outdoor_game_slots"]["free_choice_1"]
                self.assertEqual(slot["source_kind"], "daily_plan")
                for key, value in identity.items():
                    self.assertEqual(slot[key], value, key)
                self.assertEqual(slot["name"], FREE_NAME)
                self.assertEqual(slot["guidance_points"], "教师自选指导")
                self.assertEqual(slot["focus_guidance"], "教师自选重点")
                points = weekly_plan_content.parse_free_choice_objective_points(
                    slot["shared_objectives"]
                )
                self.assertEqual(len(points), point_count)
                if label == "three-not-overwritten":
                    self.assertEqual(slot["shared_objectives"], initial)
                if prefix is not None:
                    self.assertTrue(
                        slot["shared_objectives"].startswith(prefix),
                        slot["shared_objectives"],
                    )

                env_task_id = self._create_task(
                    case,
                    task_type="weekly_environment_setup",
                    target="environment_setup",
                    operation_kind=weekly_ai_service.COLUMNS,
                )
                materials_task_id = self._create_task(
                    case,
                    task_type="weekly_materials_generate",
                    target="materials",
                    operation_kind=weekly_ai_service.MATERIALS,
                )
                counts = ai_task_service.revoke_all_for_close(
                    case.session, now=ai_task_service._now()
                )
                self.assertGreaterEqual(counts["paused"], 2)
                case.session.expire_all()
                env_task = case.session.get(LocalAITask, env_task_id)
                materials_task = case.session.get(LocalAITask, materials_task_id)
                self.assertEqual(env_task.status, "paused")
                self.assertEqual(materials_task.status, "paused")
                self.assertIsNone(env_task.current_execution_id)
                self.assertIsNone(materials_task.current_execution_id)
                cancelled, abort_id, abort_kind = ai_task_service.cancel_task(
                    case.session,
                    task_id=materials_task_id,
                    expected_execution_id=None,
                    request_id=str(uuid.uuid4()),
                    source_kind="weekly_plan",
                    weekly_plan_id=case.plan_id,
                )
                self.assertEqual(cancelled["status"], "cancelled")
                self.assertIsNone(abort_id)
                self.assertEqual(abort_kind, "none")
                case.session.expire_all()
                self.assertEqual(
                    case.session.query(LocalAIExecution)
                    .filter(
                        LocalAIExecution.task_id.in_(
                            [env_task_id, materials_task_id]
                        )
                    )
                    .count(),
                    0,
                )
                self.assertEqual(
                    case.session.get(LocalAITask, env_task_id).status, "paused"
                )
                self.assertEqual(
                    case.session.get(LocalAITask, materials_task_id).status,
                    "cancelled",
                )

                self._save(case, {"theme": f"推进周稿-{label}"})
                advanced = self._current_content(case)
                advanced_slot = advanced["outdoor_game_slots"]["free_choice_1"]
                self.assertEqual(
                    advanced_slot["shared_objectives"],
                    slot["shared_objectives"],
                )
                self._validate(case)

    def test_teacher_override_daily_source_composite_saves_reselect_and_zero_ai(self) -> None:
        case = self._boot_case(free_choice_objective="1. 能沿路线骑行\n2. 能绕过障碍\n3. 能轮流游戏", configure_ai=False)
        collective_selector = self._source_selector(
            case, category="collective", section="morning_games"
        )
        free_choice_selector = self._source_selector(
            case, category="free_choice", section="morning_games"
        )
        focus_selector = self._source_selector(
            case, category="focus", section="post_group_games"
        )
        self._save(
            case,
            {
                "outdoor_game_slots": {
                    "collective_1": collective_selector,
                    "free_choice_1": free_choice_selector,
                },
                "focus_area": focus_selector,
            },
        )
        original_content = self._current_content(case)
        original_collective = copy.deepcopy(
            original_content["outdoor_game_slots"]["collective_1"]
        )
        original_free_choice = copy.deepcopy(
            original_content["outdoor_game_slots"]["free_choice_1"]
        )
        original_focus = copy.deepcopy(original_content["focus_area"])
        self.assertEqual(original_collective["source_kind"], "daily_plan")
        self.assertEqual(original_free_choice["source_kind"], "daily_plan")
        self.assertEqual(original_focus["source_kind"], "daily_plan")

        collective_edit = {
            "source_kind": "teacher_override",
            "name": "教师改写集体游戏",
            "shared_objectives": "教师改写目标一；教师改写目标二",
            "guidance_points": "教师改写集体指导",
            "focus_guidance": "教师改写集体重点",
        }
        free_choice_edit = {
            "source_kind": "teacher_override",
            "name": "教师改写自选游戏",
            "shared_objectives": "教师自选目标一\n2. 教师自选目标二\n3. 教师自选目标三",
            "guidance_points": "教师改写自选指导",
            "focus_guidance": "教师改写自选重点",
        }
        focus_edit = {
            "source_kind": "teacher_override",
            "area": "教师改写的重点区域",
            "name": "教师改写重点游戏",
            "objectives": "教师改写的重点目标",
            "guidance": "教师改写的重点指导",
            "support_strategy": "教师改写的支持策略",
        }
        self._save(
            case,
            {
                "outdoor_game_slots": {
                    "collective_1": collective_edit,
                    "free_choice_1": free_choice_edit,
                },
                "focus_area": focus_edit,
            },
        )
        edited = self._current_content(case)
        edited_collective = edited["outdoor_game_slots"]["collective_1"]
        edited_free_choice = edited["outdoor_game_slots"]["free_choice_1"]
        edited_focus = edited["focus_area"]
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
            self.assertEqual(
                edited_collective[key], original_collective[key], key
            )
            self.assertEqual(
                edited_free_choice[key], original_free_choice[key], key
            )
            self.assertEqual(edited_focus[key], original_focus[key], key)
        for key in (
            "name",
            "shared_objectives",
            "guidance_points",
            "focus_guidance",
        ):
            self.assertEqual(edited_collective[key], collective_edit[key], key)
            self.assertEqual(edited_free_choice[key], free_choice_edit[key], key)
        for key in (
            "area",
            "name",
            "objectives",
            "guidance",
            "support_strategy",
        ):
            self.assertEqual(edited_focus[key], focus_edit[key], key)
        self.assertEqual(edited_focus["context_kind"], original_focus["context_kind"])
        self.assertEqual(
            self._ai_row_counts(case),
            {
                "tasks": 0,
                "candidates": 0,
                "inputs": 0,
                "executions": 0,
                "adoptions": 0,
                "operations": 0,
            },
        )
        self._validate(case)

        self._save(
            case,
            {
                "theme": "随后保存的主题",
                "weekly_columns": {"key_week_focus": "随后保存的重点"},
            },
        )
        subsequent = self._current_content(case)
        self.assertEqual(subsequent["theme"], "随后保存的主题")
        self.assertEqual(
            subsequent["outdoor_game_slots"]["collective_1"],
            edited_collective,
        )
        self.assertEqual(
            subsequent["outdoor_game_slots"]["free_choice_1"],
            edited_free_choice,
        )
        self.assertEqual(subsequent["focus_area"], edited_focus)
        self.assertEqual(
            self._ai_row_counts(case)["tasks"], 0
        )
        self._validate(case)

        self._save(
            case,
            {
                "outdoor_game_slots": {
                    "collective_1": collective_selector,
                    "free_choice_1": free_choice_selector,
                },
                "focus_area": focus_selector,
            },
        )
        reselected = self._current_content(case)
        self.assertEqual(
            reselected["outdoor_game_slots"]["collective_1"],
            original_collective,
        )
        self.assertEqual(
            reselected["outdoor_game_slots"]["free_choice_1"],
            original_free_choice,
        )
        self.assertEqual(reselected["focus_area"], original_focus)
        self.assertEqual(self._ai_row_counts(case)["tasks"], 0)
        self._validate(case)

    def test_daily_source_game_candidate_teacher_edit_before_adoption_validates(self) -> None:
        for scope in ("collective_1", "free_choice_1"):
            with self.subTest(scope=scope):
                case = self._boot_case(
                    free_choice_objective="1. 能沿路线骑行\n2. 能绕过障碍\n3. 能轮流游戏"
                )
                result, created = weekly_ai_service.create_weekly_tasks(
                    case.session,
                    runtime=case.runtime,
                    profile_id=case.profile.id,
                    plan_id=case.plan_id,
                    request_id=str(uuid.uuid4()),
                    expected_draft_version=case.version,
                    operation_kind=weekly_ai_service.GAMES,
                    task_specs=[
                        weekly_ai_service.WeeklyTaskSpec(
                            "weekly_games_select", "games"
                        )
                    ],
                    game_scope=scope,
                )
                self.assertTrue(created)
                claim = ai_task_service.claim_next(
                    case.runtime, now=ai_task_service._now(), started_ticks=1
                )
                self.assertIsNotNone(claim)
                self.assertEqual(claim.payload.get("game_scope"), scope)
                self.assertTrue(
                    ai_task_service.commit_dispatch_mark(
                        case.session, claim, ai_task_service._now()
                    )
                )
                group_kind = "collective" if scope.startswith("collective") else "free_choice"
                morning = [
                    (group, game)
                    for day in claim.payload["days"]
                    for group in day["morning_games"]
                    if group["group_kind"] == group_kind
                    for game in group["games"]
                ]
                self.assertEqual(len(morning), 1)
                source_group, source_game = morning[0]
                slots = {
                    "collective_1": None,
                    "collective_2": None,
                    "free_choice_1": None,
                }
                slots[scope] = {
                    "kind": "source",
                    "source_handle": source_game["source_handle"],
                }
                self.assertTrue(
                    ai_task_service.finalize_success(
                        case.session,
                        claim,
                        {
                            "kind": "success",
                            "candidate_text": json.dumps(
                                {
                                    "outdoor_game_slots": slots,
                                    "focus_area": None,
                                },
                                ensure_ascii=False,
                            ),
                        },
                        ai_task_service._now(),
                    )
                )
                case.session.expire_all()
                candidate = case.session.scalars(
                    select(LocalAICandidate).where(
                        LocalAICandidate.task_id == claim.task_id
                    )
                ).one()
                original_candidate_slot = copy.deepcopy(
                    candidate.raw_candidate_json["outdoor_game_slots"][scope]
                )
                self.assertEqual(
                    original_candidate_slot["source_kind"], "daily_plan"
                )
                edit = {
                    "outdoor_game_slots": {
                        scope: {
                            "name": f"教师先改的{scope}游戏",
                            "shared_objectives": "1. 教师目标一\n2. 教师目标二\n3. 教师目标三",
                            "guidance_points": "教师先改的指导",
                            "focus_guidance": "教师先改的重点",
                        }
                    }
                }
                preview = weekly_ai_adoption.preview_adoption(
                    case.session,
                    runtime=case.runtime,
                    profile_id=case.profile.id,
                    plan_id=case.plan_id,
                    expected_draft_version=case.version,
                    selections=[
                        {
                            "candidate_id": candidate.id,
                            "target": "games",
                            "edit": edit,
                        }
                    ],
                    launch_id=case.runtime.launch_id,
                    session_scope_hash=SESSION_SCOPE,
                )
                adopted = weekly_ai_adoption.adopt(
                    case.session,
                    runtime=case.runtime,
                    profile_id=case.profile.id,
                    plan_id=case.plan_id,
                    request_id=str(uuid.uuid4()),
                    expected_draft_version=case.version,
                    preview_token=preview["preview_token"],
                    launch_id=case.runtime.launch_id,
                    session_scope_hash=SESSION_SCOPE,
                )
                case.version = adopted["draft"]["version"]
                adopted_content = self._current_content(case)
                slot = adopted_content["outdoor_game_slots"][scope]
                self.assertEqual(slot["source_kind"], "daily_plan")
                for key in (
                    "daily_plan_id",
                    "content_id",
                    "content_version",
                    "content_hash",
                    "section",
                    "group_id",
                    "game_id",
                ):
                    self.assertEqual(
                        slot[key], original_candidate_slot[key], key
                    )
                self.assertEqual(slot["name"], edit["outdoor_game_slots"][scope]["name"])
                self.assertEqual(
                    slot["shared_objectives"],
                    edit["outdoor_game_slots"][scope]["shared_objectives"],
                )
                self.assertEqual(
                    slot["guidance_points"],
                    edit["outdoor_game_slots"][scope]["guidance_points"],
                )
                self.assertEqual(
                    slot["focus_guidance"],
                    edit["outdoor_game_slots"][scope]["focus_guidance"],
                )
                receipt = adopted_content["ai_provenance"]["game_scopes"][scope]
                adopted_original = receipt["adopted_value"][
                    "outdoor_game_slots"
                ][scope]
                self.assertEqual(adopted_original["source_kind"], "daily_plan")
                self.assertEqual(
                    adopted_original["name"], original_candidate_slot["name"]
                )
                self.assertEqual(
                    adopted_original["shared_objectives"],
                    source_group["shared_objectives"],
                )
                self.assertTrue(receipt["manual_edited"])

                self._save(case, {"theme": f"候选修改后保存-{scope}"})
                saved_content = self._current_content(case)
                self.assertEqual(
                    saved_content["outdoor_game_slots"][scope]["name"],
                    edit["outdoor_game_slots"][scope]["name"],
                )
                self._validate(case)

    def test_forged_evidence_tampered_source_and_dependencies_rejected_after_rehash(self) -> None:
        case = self._boot_case(
            free_choice_objective="一、观察。二、尝试。"
        )
        selector = self._source_selector(
            case, category="free_choice", section="morning_games"
        )
        self._save(case, {"outdoor_game_slots": {"free_choice_1": selector}})
        self._adopt_scoped_free_choice(case, objective="①观察②尝试③轮流")
        self._create_task(
            case,
            task_type="weekly_environment_setup",
            target="environment_setup",
            operation_kind=weekly_ai_service.COLUMNS,
        )
        self._create_task(
            case,
            task_type="weekly_materials_generate",
            target="materials",
            operation_kind=weekly_ai_service.MATERIALS,
        )
        # The valid synthetic archive must validate before any tampered copy
        # is rejected, otherwise the negative assertions prove nothing.
        self._validate(case)

        def forged_receipt(body: dict) -> None:
            receipt = body["ai_provenance"]["game_scopes"]["free_choice_1"]
            slot = receipt["adopted_value"]["outdoor_game_slots"]["free_choice_1"]
            slot["shared_objectives"] = "一、观察。二、尝试。\n3. 伪造目标"
            receipt["adopted_value_hash"] = weekly_plan_content.content_hash(
                receipt["adopted_value"]
            )
            receipt["manual_edited"] = True

        forged = self._copy_db(case)
        self._mutate_latest_content(forged, forged_receipt)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(forged)

        def forged_candidate(body: dict) -> None:
            body["ai_provenance"]["game_scopes"]["free_choice_1"][
                "candidate_id"
            ] = uuid.uuid4().hex

        forged_chain = self._copy_db(case)
        self._mutate_latest_content(forged_chain, forged_candidate)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(forged_chain)

        def mark_receipt_edited(body: dict) -> None:
            body["ai_provenance"]["game_scopes"]["free_choice_1"][
                "manual_edited"
            ] = True

        def tampered_source_hash(body: dict) -> None:
            body["outdoor_game_slots"]["free_choice_1"][
                "content_hash"
            ] = "f" * 64
            mark_receipt_edited(body)

        source_hash = self._copy_db(case)
        self._mutate_latest_content(source_hash, tampered_source_hash)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(source_hash)

        def tampered_source_plan(body: dict) -> None:
            body["outdoor_game_slots"]["free_choice_1"][
                "daily_plan_id"
            ] = uuid.uuid4().hex
            mark_receipt_edited(body)

        source_plan = self._copy_db(case)
        self._mutate_latest_content(source_plan, tampered_source_plan)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(source_plan)

        def tampered_source_group(body: dict) -> None:
            body["outdoor_game_slots"]["free_choice_1"][
                "group_id"
            ] = uuid.uuid4().hex
            mark_receipt_edited(body)

        source_group = self._copy_db(case)
        self._mutate_latest_content(source_group, tampered_source_group)
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(source_group)

        def tamper_selected_value(dependencies: dict) -> None:
            dependencies["selected"]["outdoor_game_slots"]["free_choice_1"][
                "value"
            ]["shared_objectives"] = "一、观察。二、尝试。\n3. 伪造依赖"

        def tamper_selected_payload(payload: dict) -> None:
            payload["selection"]["outdoor_game_slots"]["free_choice_1"][
                "shared_objectives"
            ] = "一、观察。二、尝试。\n3. 伪造依赖"

        dependency_selected = self._copy_db(case)
        self._mutate_input(
            dependency_selected,
            task_type="weekly_environment_setup",
            mutate_dependencies=tamper_selected_value,
            mutate_payload=tamper_selected_payload,
            recompute_dependency_hash=True,
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(dependency_selected)

        def tamper_materials_payload(payload: dict) -> None:
            payload["selection"]["outdoor_game_slots"]["free_choice_1"][
                "shared_objectives"
            ] = "一、观察。二、尝试。\n3. 伪造材料依赖"

        dependency_payload = self._copy_db(case)
        self._mutate_input(
            dependency_payload,
            task_type="weekly_materials_generate",
            mutate_payload=tamper_materials_payload,
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(dependency_payload)

        def tamper_manifest(dependencies: dict) -> None:
            dependencies["_server_manifest"]["plan"][
                "content_hash"
            ] = "e" * 64

        dependency_manifest = self._copy_db(case)
        self._mutate_input(
            dependency_manifest,
            task_type="weekly_environment_setup",
            mutate_dependencies=tamper_manifest,
            recompute_dependency_hash=True,
        )
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_path(dependency_manifest)


if __name__ == "__main__":
    unittest.main()
