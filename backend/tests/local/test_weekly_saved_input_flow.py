"""Full-chain synthetic tests for weekly saved-text AI inputs (V1/V2).

Drives the real local weekly services, a deterministic fake transport and real
SQLite backups.  No network, provider, real data or old package is touched.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import unittest
import uuid
from collections.abc import Mapping

from sqlalchemy import select

from app.local import (
    ai_task_service,
    backup_validate,
    daily_plan_service,
    weekly_ai_adoption,
    weekly_ai_contracts as contracts,
    weekly_ai_inputs as inputs,
    weekly_ai_service,
    weekly_ai_sources,
    weekly_materials,
    weekly_plan_content as content_mod,
    weekly_plan_service,
)
from app.local.models import (
    LocalAICandidate,
    LocalAIExecution,
    LocalAIInput,
    LocalAITask,
    LocalDailyPlan,
    LocalWeeklyPlan,
    LocalWeeklyPlanContent,
)
from tests.local.test_weekly_ai_service import DAY, WeeklyAIServiceFixture
from tests.local.weekly_ai_fake_transport import FakeWeeklyTransport, fake_candidate

FREE_NAME = "自选骑行闯关"
MANUAL_NAME = "手工游戏"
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
BIZ_KEYS = frozenset(
    {
        "schema_version",
        "task_type",
        "target",
        "grade",
        "theme",
        "manual_text",
        "daily_sources",
        "selected",
        "config",
        "calendar",
    }
)
MORNING_HANDLE_KEYS = frozenset(
    {
        "kind",
        "date",
        "daily_plan_id",
        "content_id",
        "content_version",
        "content_hash",
        "group_id",
        "group_kind",
        "game_id",
        "name",
        "shared_objectives",
        "guidance_points",
        "focus_guidance",
    }
)
POST_HANDLE_KEYS = frozenset(
    {
        "kind",
        "date",
        "daily_plan_id",
        "content_id",
        "content_version",
        "content_hash",
        "group_id",
        "context_kind",
        "area",
        "game_id",
        "name",
        "objectives",
        "guidance",
        "support_strategy",
    }
)
SAVED_COLLECTIVE = {
    "name": "周稿改编游戏",
    "shared_objectives": "周稿共同目标",
    "guidance_points": "周稿安全指导",
    "focus_guidance": "材料准备：益智区：拼图、棋类、卡片",
}
SAVED_FOCUS = {
    "area": "周稿建构区",
    "name": "周稿搭小桥",
    "objectives": "区域材料：建构区：积木、纸盒、小汽车",
    "guidance": "周稿协商指导",
    "support_strategy": "周稿支持策略",
}


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


class WeeklySavedInputFlowTests(WeeklyAIServiceFixture):
    def setUp(self) -> None:
        super().setUp()
        daily = self.session.scalars(select(LocalDailyPlan)).one()
        detail = daily_plan_service.get_plan(self.session, plan_id=daily.id)
        adopted = copy.deepcopy(detail["content"]["adopted_content"])
        adopted["morning_games"].append(
            {
                "group_kind": "free_choice",
                "games": [{"name": FREE_NAME}],
                "shared_objectives": "",
                "guidance_points": "教师自选指导",
                "focus_guidance": "教师自选重点",
            }
        )
        daily_plan_service.save(
            self.session,
            plan_id=daily.id,
            expected_content_version=detail["content"]["version"],
            adopted_content=adopted,
        )
        self.session.expire_all()
        refreshed = self._refresh_plan()
        self.version = refreshed["draft"]["version"]
        self.session.expire_all()

    # -- shared ORM helpers ------------------------------------------------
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
        self.session.expire_all()
        return saved

    def _source_selector(self, category: str, section: str) -> dict:
        self.session.expire_all()
        detail = weekly_plan_service.get_detail(
            self.session, profile_id=self.profile.id, plan_id=self.plan_id
        )
        matches = [
            item
            for item in detail["source_candidates"]
            if item["category"] == category
            and item["section"] == section
            and item["date"] == DAY.isoformat()
        ]
        self.assertEqual(len(matches), 1, matches)
        return {key: matches[0][key] for key in SELECTOR_KEYS}

    def _select_sources(self) -> dict:
        collective = self._source_selector("collective", "morning_games")
        free_choice = self._source_selector("free_choice", "morning_games")
        focus = self._source_selector("focus", "post_group_games")
        manual = {
            "source_kind": "manual",
            "manual_item_id": None,
            "client_key": f"manual-{uuid.uuid4().hex[:8]}",
            "name": MANUAL_NAME,
            "shared_objectives": "手工目标",
            "guidance_points": "手工指导",
            "focus_guidance": "手工重点",
        }
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": collective,
                    "collective_2": manual,
                    "free_choice_1": free_choice,
                },
                "focus_area": focus,
            }
        )
        return {
            "collective": collective,
            "free_choice": free_choice,
            "focus": focus,
        }

    def _create_task(
        self,
        task_type: str,
        target: str,
        operation_kind: str,
        *,
        game_scope: str | None = None,
    ) -> str:
        result, created = weekly_ai_service.create_weekly_tasks(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=self.version,
            operation_kind=operation_kind,
            task_specs=[weekly_ai_service.WeeklyTaskSpec(task_type, target)],
            game_scope=game_scope,
        )
        self.assertTrue(created)
        self.session.expire_all()
        return result["tasks"][0]["task_id"]

    def _rows(self, task_id: str) -> tuple[LocalAITask, LocalAIInput]:
        self.session.expire_all()
        task = self.session.get(LocalAITask, task_id)
        self.assertIsNotNone(task)
        inp = self.session.get(LocalAIInput, task.input_id)
        self.assertIsNotNone(inp)
        return task, inp

    def _claim_and_finalize(
        self, task_id: str, candidate_value: dict
    ) -> tuple[object, LocalAICandidate, FakeWeeklyTransport]:
        claim = ai_task_service.claim_next(
            self.runtime, now=ai_task_service._now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertEqual(claim.task_id, task_id)
        self.assertEqual(claim.source_kind, "weekly_plan")
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(
                self.session, claim, ai_task_service._now()
            )
        )
        transport = FakeWeeklyTransport([fake_candidate(candidate_value)])
        text = transport.send(claim.payload)
        self.assertEqual(transport.remaining, 0)
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {"kind": "success", "candidate_text": text},
                ai_task_service._now(),
            )
        )
        self.session.expire_all()
        candidate = self.session.scalars(
            select(LocalAICandidate).where(LocalAICandidate.task_id == task_id)
        ).one()
        return claim, candidate, transport

    def _preview_and_adopt(
        self, candidate_id: str, target: str
    ) -> tuple[dict, dict]:
        preview = weekly_ai_adoption.preview_adoption(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            expected_draft_version=self.version,
            selections=[{"candidate_id": candidate_id, "target": target}],
            launch_id=self.runtime.launch_id,
            session_scope_hash="scope",
        )
        self.assertEqual(preview["draft"]["version"], self.version)
        adopted = weekly_ai_adoption.adopt(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            request_id=str(uuid.uuid4()),
            expected_draft_version=self.version,
            preview_token=preview["preview_token"],
            launch_id=self.runtime.launch_id,
            session_scope_hash="scope",
        )
        self.assertEqual(adopted["draft"]["version"], self.version + 1)
        self.version = adopted["draft"]["version"]
        self.session.expire_all()
        return preview, adopted

    def _current_content(self) -> tuple[dict, LocalWeeklyPlanContent]:
        self.session.expire_all()
        plan = self.session.get(LocalWeeklyPlan, self.plan_id)
        row = self.session.get(LocalWeeklyPlanContent, plan.current_draft_id)
        self.assertIsNotNone(row)
        return copy.deepcopy(row.content_json), row

    def _live_inputs(self) -> tuple[dict, LocalWeeklyPlanContent]:
        self.session.expire_all()
        plan = self.session.get(LocalWeeklyPlan, self.plan_id)
        row = self.session.get(LocalWeeklyPlanContent, plan.current_draft_id)
        raw = weekly_ai_sources.load_raw_manifest(
            self.session, plan=plan, content=row
        )
        return raw, row

    def _project(self, task_type: str, **kwargs):
        raw, row = self._live_inputs()
        projection = inputs.project_weekly_input(
            task_type, raw, row.content_json, **kwargs
        )
        return projection, raw, row

    def _daily_contents(self, content_json: dict | None = None) -> dict:
        if content_json is None:
            content_json, _ = self._current_content()
        keys: set[tuple[str, str]] = set()

        def add(value: object) -> None:
            if (
                isinstance(value, Mapping)
                and value.get("source_kind") == "daily_plan"
            ):
                keys.add((value["daily_plan_id"], value["content_id"]))

        for value in (content_json.get("outdoor_game_slots") or {}).values():
            add(value)
        add(content_json.get("focus_area"))
        return weekly_ai_sources.load_daily_contents(self.session, keys=keys)

    def _reject_stored(
        self,
        *,
        task_type: str,
        payload: object,
        dependencies: Mapping,
        content_json: dict,
        plan_identity: Mapping,
        daily_contents: object,
        input_schema_version: object = 2,
    ) -> None:
        with self.assertRaises(contracts.WeeklyAIContractError) as caught:
            inputs.validate_stored_weekly_input(
                task_type,
                payload,
                dependencies,
                content_json,
                plan_identity=plan_identity,
                daily_contents=daily_contents,
                input_schema_version=input_schema_version,
            )
        self.assertEqual(caught.exception.code, "WEEKLY_AI_INPUT_INVALID")

    def _copy_db(self, name: str):
        self.session.commit()
        target = self.tmp_root / name
        source = sqlite3.connect(str(self.runtime.db_path))
        dest = sqlite3.connect(str(target))
        try:
            source.backup(dest)
        finally:
            dest.close()
            source.close()
        return target

    def _validate_backup(self, path) -> dict:
        scratch = self.tmp_root / f"scratch-{path.stem}"
        scratch.mkdir(exist_ok=True)
        return backup_validate.validate_database(
            path,
            migrate_old=False,
            require_current=True,
            scratch_dir=scratch,
        )

    def _assert_backup_rejected(self, path) -> None:
        with self.assertRaises(backup_validate.BackupValidationError):
            self._validate_backup(path)

    def _mutate_input_db(
        self,
        path,
        task_type: str,
        mutate,
        *,
        recompute_hash: bool = False,
    ) -> None:
        connection = sqlite3.connect(str(path))
        try:
            row = connection.execute(
                "SELECT i.id, i.dependencies_json FROM local_ai_inputs i "
                "JOIN local_ai_tasks t ON t.input_id = i.id "
                "WHERE t.task_type = ? AND t.source_kind = 'weekly_plan' "
                "ORDER BY t.created_at DESC, t.id DESC LIMIT 1",
                (task_type,),
            ).fetchone()
            self.assertIsNotNone(row)
            dependencies = (
                json.loads(row[1]) if isinstance(row[1], str) else dict(row[1])
            )
            mutate(dependencies)
            if recompute_hash:
                connection.execute(
                    "UPDATE local_ai_inputs SET dependencies_json=?, "
                    "dependency_hash=? WHERE id=?",
                    (
                        json.dumps(dependencies, ensure_ascii=False),
                        inputs.dependency_hash(dependencies),
                        row[0],
                    ),
                )
            else:
                connection.execute(
                    "UPDATE local_ai_inputs SET dependencies_json=? WHERE id=?",
                    (json.dumps(dependencies, ensure_ascii=False), row[0]),
                )
            connection.commit()
        finally:
            connection.close()

    # -- verification helpers ---------------------------------------------
    def _assert_v1(self, projection, *, changed_collective: bool = False) -> None:
        manifest = projection.server_manifest
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(projection.payload["schema_version"], 1)
        self.assertEqual(projection.dependencies["schema_version"], 1)
        self.assertEqual(
            set(inputs.build_business_dependency_view(projection.dependencies)),
            set(BIZ_KEYS),
        )
        kinds = {entry["kind"] for entry in manifest["handles"].values()}
        self.assertTrue(
            kinds <= {"morning_game", "post_group_game", "config_location", "manual_outdoor"}
        )
        selection = projection.payload["selection"]
        self.assertEqual(
            selection["outdoor_game_slots"]["collective_1"]["origin"],
            "daily_plan",
        )
        self.assertEqual(
            selection["outdoor_game_slots"]["collective_2"]["origin"], "manual"
        )
        self.assertEqual(
            selection["outdoor_game_slots"]["free_choice_1"]["origin"],
            "daily_plan",
        )
        self.assertEqual(selection["focus_area"]["origin"], "daily_plan")
        collective = projection.dependencies["selected"]["outdoor_game_slots"][
            "collective_1"
        ]["value"]
        self.assertEqual(collective["source_kind"], "daily_plan")
        if changed_collective:
            self.assertEqual(collective["name"], "老狼老狼几点了")
            self.assertEqual(collective["shared_objectives"], "听信号")
            self.assertEqual(collective["guidance_points"], "注意安全")
            self.assertEqual(collective["focus_guidance"], "观察反应")

    def _assert_v2(
        self,
        projection,
        content_json: dict,
        selectors: dict,
        *,
        collective_text: Mapping,
        focus_text: Mapping,
        expect_free_changed: bool,
        expect_focus_changed: bool,
    ) -> tuple[str, str]:
        manifest = projection.server_manifest
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(projection.payload["schema_version"], 1)
        self.assertEqual(projection.dependencies["schema_version"], 1)
        self.assertEqual(
            set(inputs.build_business_dependency_view(projection.dependencies)),
            set(BIZ_KEYS),
        )
        self.assertEqual(
            projection.dependencies["selected"],
            weekly_materials.build_selected_basis(grade="middle", content=content_json),
        )
        selection = projection.payload["selection"]

        c_entry = selection["outdoor_game_slots"]["collective_1"]
        c_handle = c_entry["source_handle"]
        self.assertEqual(c_entry["origin"], "weekly_saved")
        self.assertTrue(c_handle.startswith("w"))
        c_source = manifest["handles"][c_handle]
        self.assertEqual(set(c_source), MORNING_HANDLE_KEYS)
        self.assertEqual(c_source["kind"], "weekly_morning_game")
        self.assertEqual(c_source["date"], DAY.isoformat())
        for key in (
            "daily_plan_id",
            "content_id",
            "content_version",
            "content_hash",
            "group_id",
            "game_id",
        ):
            self.assertEqual(c_source[key], selectors["collective"][key], key)
        self.assertEqual(c_source["group_kind"], "collective")
        for key, value in collective_text.items():
            self.assertEqual(c_source[key], value, key)
        self.assertEqual(selection["outdoor_game_slots"]["collective_2"]["origin"], "manual")
        manual_source = manifest["handles"][
            selection["outdoor_game_slots"]["collective_2"]["source_handle"]
        ]
        self.assertEqual(manual_source["kind"], "manual_outdoor")
        self.assertNotIn("date", projection.dependencies["selected"]["outdoor_game_slots"]["collective_1"]["value"])

        free_entry = selection["outdoor_game_slots"]["free_choice_1"]
        free_handle = free_entry["source_handle"]
        if expect_free_changed:
            self.assertEqual(free_entry["origin"], "weekly_saved")
            self.assertTrue(free_handle.startswith("w"))
            free_source = manifest["handles"][free_handle]
            self.assertEqual(set(free_source), MORNING_HANDLE_KEYS)
            self.assertEqual(free_source["kind"], "weekly_morning_game")
            self.assertEqual(free_source["date"], DAY.isoformat())
            for key in (
                "daily_plan_id",
                "content_id",
                "content_version",
                "content_hash",
                "group_id",
                "game_id",
            ):
                self.assertEqual(free_source[key], selectors["free_choice"][key], key)
            self.assertEqual(free_source["group_kind"], "free_choice")
            self.assertEqual(free_source["name"], FREE_NAME)
            self.assertEqual(
                free_source["shared_objectives"],
                content_json["outdoor_game_slots"]["free_choice_1"][
                    "shared_objectives"
                ],
            )
            self.assertEqual(free_source["guidance_points"], "教师自选指导")
            self.assertEqual(free_source["focus_guidance"], "教师自选重点")
        else:
            self.assertEqual(free_entry["origin"], "daily_plan")
            self.assertTrue(free_handle.startswith("m"))
            self.assertEqual(
                manifest["handles"][free_handle]["kind"], "morning_game"
            )

        f_entry = selection["focus_area"]
        f_handle = f_entry["source_handle"]
        f_source = manifest["handles"][f_handle]
        self.assertEqual(set(f_source), POST_HANDLE_KEYS)
        self.assertEqual(f_source["date"], DAY.isoformat())
        for key in (
            "daily_plan_id",
            "content_id",
            "content_version",
            "content_hash",
            "group_id",
            "game_id",
        ):
            self.assertEqual(f_source[key], selectors["focus"][key], key)
        self.assertEqual(f_source["context_kind"], "area")
        if expect_focus_changed:
            self.assertEqual(f_entry["origin"], "weekly_saved")
            self.assertTrue(f_handle.startswith("q"))
            self.assertEqual(f_source["kind"], "weekly_post_group_game")
        else:
            self.assertEqual(f_entry["origin"], "daily_plan")
            self.assertTrue(f_handle.startswith("p"))
            self.assertEqual(f_source["kind"], "post_group_game")
        for key, value in focus_text.items():
            self.assertEqual(f_source[key], value, key)
        return c_handle, f_handle

    # -- tests -------------------------------------------------------------
    def test_v1_no_change_full_chain_and_v1_v2_coexistence(self) -> None:
        selectors = self._select_sources()
        content_json, _ = self._current_content()

        env_projection, raw, row = self._project("weekly_environment_setup")
        forced_v1, _, _ = self._project(
            "weekly_environment_setup", input_schema_version=1
        )
        self._assert_v1(env_projection)
        self.assertEqual(forced_v1.payload, env_projection.payload)
        self.assertEqual(forced_v1.dependencies, env_projection.dependencies)
        self.assertEqual(forced_v1.dependency_hash, env_projection.dependency_hash)
        self.assertEqual(forced_v1.target_hashes, env_projection.target_hashes)
        self.assertEqual(forced_v1.server_manifest, env_projection.server_manifest)
        materials_projection, _, _ = self._project("weekly_materials_generate")
        self._assert_v1(materials_projection)
        daily_contents = self._daily_contents(content_json)
        validated = inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            env_projection.payload,
            env_projection.dependencies,
            row.content_json,
            plan_identity=env_projection.server_manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=1,
        )
        self.assertEqual(validated.dependency_hash, env_projection.dependency_hash)

        env_task_id = self._create_task(
            "weekly_environment_setup",
            "environment_setup",
            weekly_ai_service.COLUMNS,
        )
        _task, env_input = self._rows(env_task_id)
        self.assertEqual(env_input.input_schema_version, 1)
        self.assertEqual(
            env_input.dependencies_json["_server_manifest"]["schema_version"], 1
        )
        env_claim, env_candidate, _ = self._claim_and_finalize(
            env_task_id, {"text": "1. 创设环境一\n2. 创设环境二\n3. 创设环境三"}
        )
        self.assertEqual(env_claim.payload["schema_version"], 1)
        self.assertEqual(env_candidate.schema_version, 1)
        self.assertEqual(env_candidate.contract_version, 1)
        self._preview_and_adopt(env_candidate.id, "environment_setup")
        content_json, _ = self._current_content()
        self.assertEqual(
            content_json["weekly_columns"]["environment_setup"],
            env_candidate.raw_candidate_json["text"],
        )

        material_task_id = self._create_task(
            "weekly_materials_generate",
            "materials",
            weekly_ai_service.MATERIALS,
        )
        _task, material_input = self._rows(material_task_id)
        self.assertEqual(material_input.input_schema_version, 1)
        self.assertEqual(
            material_input.dependencies_json["_server_manifest"]["schema_version"],
            1,
        )
        material_claim, material_candidate, _ = self._claim_and_finalize(
            material_task_id,
            {
                "items": [
                    {
                        "text": "积木、绘本、彩笔",
                        "origin": "suggested",
                        "evidence_refs": [],
                    }
                ]
            },
        )
        self.assertEqual(material_claim.payload["schema_version"], 1)
        self.assertEqual(material_candidate.schema_version, 1)
        self.assertEqual(material_candidate.contract_version, 2)
        self._preview_and_adopt(material_candidate.id, "materials")
        content_json, _ = self._current_content()
        self.assertEqual(content_json["materials"], "积木、绘本、彩笔")

        _task, env_input = self._rows(env_task_id)
        _task, material_input = self._rows(material_task_id)
        old_v1 = {
            env_task_id: (
                env_input.input_schema_version,
                copy.deepcopy(env_input.payload_json),
                copy.deepcopy(env_input.dependencies_json),
                env_input.dependency_hash,
            ),
            material_task_id: (
                material_input.input_schema_version,
                copy.deepcopy(material_input.payload_json),
                copy.deepcopy(material_input.dependencies_json),
                material_input.dependency_hash,
            ),
        }

        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "name": "周稿改名游戏",
                        "shared_objectives": "周稿新目标",
                        "guidance_points": "周稿新指导",
                        "focus_guidance": "周稿新重点",
                    }
                }
            }
        )
        env_v2_id = self._create_task(
            "weekly_environment_setup",
            "environment_setup",
            weekly_ai_service.COLUMNS,
        )
        material_v2_id = self._create_task(
            "weekly_materials_generate",
            "materials",
            weekly_ai_service.MATERIALS,
        )
        content_json, _ = self._current_content()
        for task_id, task_type in (
            (env_v2_id, "weekly_environment_setup"),
            (material_v2_id, "weekly_materials_generate"),
        ):
            _task, inp = self._rows(task_id)
            self.assertEqual(inp.input_schema_version, 2)
            self.assertEqual(
                inp.dependencies_json["_server_manifest"]["schema_version"], 2
            )
            projection, _, _ = self._project(task_type)
            self._assert_v2(
                projection,
                content_json,
                selectors,
                collective_text={
                    "name": "周稿改名游戏",
                    "shared_objectives": "周稿新目标",
                    "guidance_points": "周稿新指导",
                    "focus_guidance": "周稿新重点",
                },
                focus_text={
                    "area": "积木区",
                    "name": "搭小桥",
                    "objectives": "合作",
                    "guidance": "协商",
                    "support_strategy": "提供材料",
                },
                expect_free_changed=False,
                expect_focus_changed=False,
            )

        self.session.expire_all()
        for task_id, expected in old_v1.items():
            _task, inp = self._rows(task_id)
            self.assertEqual(
                (
                    inp.input_schema_version,
                    inp.payload_json,
                    inp.dependencies_json,
                    inp.dependency_hash,
                ),
                expected,
            )
        old_v1_draft_id = env_input.weekly_draft_id
        old_content = self.session.get(LocalWeeklyPlanContent, old_v1_draft_id)
        old_daily_contents = self._daily_contents(old_content.content_json)
        old_payload = old_v1[env_task_id][1]
        old_deps = old_v1[env_task_id][2]
        old_validated = inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            old_payload,
            old_deps,
            old_content.content_json,
            plan_identity=old_deps["_server_manifest"]["plan"],
            daily_contents=old_daily_contents,
            input_schema_version=1,
        )
        self.assertEqual(old_validated.dependency_hash, old_v1[env_task_id][3])
        self._reject_stored(
            task_type="weekly_environment_setup",
            payload=old_payload,
            dependencies=old_deps,
            content_json=old_content.content_json,
            plan_identity=old_deps["_server_manifest"]["plan"],
            daily_contents=old_daily_contents,
            input_schema_version=2,
        )

        self._validate_backup(self._copy_db("v1-v2-coexist.db"))

    def test_v2_saved_text_material_evidence_stale_and_backup_tampers(self) -> None:
        selectors = self._select_sources()
        # 目标补齐：从空白自选目标生成并采用真实目标，仍保留日来源身份。
        fill_task_id = self._create_task(
            "weekly_games_select",
            "games",
            weekly_ai_service.GAMES,
            game_scope="free_choice_1",
        )
        fill_claim, fill_candidate, _ = self._claim_and_finalize(
            fill_task_id,
            {
                "outdoor_game_slots": {
                    "collective_1": None,
                    "collective_2": None,
                    "free_choice_1": {
                        "kind": "ai_supplement",
                        "name": FREE_NAME,
                        "shared_objectives": "能选择自己的路线；能控制速度绕过障碍；能和同伴轮流骑行",
                        "guidance_points": "模型指导",
                        "focus_guidance": "模型重点",
                        "basis_handles": [],
                    },
                },
                "focus_area": None,
            },
        )
        self.assertEqual(fill_claim.payload.get("game_scope"), "free_choice_1")
        self.assertEqual(fill_candidate.schema_version, 1)
        self._preview_and_adopt(fill_candidate.id, "games")
        content_json, _ = self._current_content()
        filled_free = content_json["outdoor_game_slots"]["free_choice_1"]
        self.assertEqual(filled_free["source_kind"], "daily_plan")
        for key in (
            "daily_plan_id",
            "content_id",
            "content_version",
            "content_hash",
            "group_id",
            "game_id",
        ):
            self.assertEqual(filled_free[key], selectors["free_choice"][key], key)
        self.assertEqual(
            len(content_mod.parse_free_choice_objective_points(filled_free["shared_objectives"])),
            3,
        )

        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        **SAVED_COLLECTIVE,
                    }
                },
                "focus_area": {
                    "source_kind": "teacher_override",
                    **SAVED_FOCUS,
                },
            }
        )

        env_task_id = self._create_task(
            "weekly_environment_setup",
            "environment_setup",
            weekly_ai_service.COLUMNS,
        )
        _task, env_input = self._rows(env_task_id)
        content_json, _ = self._current_content()
        self.assertEqual(env_input.input_schema_version, 2)
        self.assertEqual(
            env_input.dependencies_json["_server_manifest"]["schema_version"], 2
        )
        env_projection, _, _ = self._project("weekly_environment_setup")
        self._assert_v2(
            env_projection,
            content_json,
            selectors,
            collective_text=SAVED_COLLECTIVE,
            focus_text=SAVED_FOCUS,
            expect_free_changed=True,
            expect_focus_changed=True,
        )
        env_claim, env_candidate, _ = self._claim_and_finalize(
            env_task_id, {"text": "1. 创设一\n2. 创设二\n3. 创设三"}
        )
        self.assertEqual(env_claim.payload["schema_version"], 1)
        self.assertIn(
            "weekly_saved",
            {
                env_claim.payload["selection"]["outdoor_game_slots"][
                    "collective_1"
                ]["origin"],
                env_claim.payload["selection"]["outdoor_game_slots"][
                    "free_choice_1"
                ]["origin"],
                env_claim.payload["selection"]["focus_area"]["origin"],
            },
        )
        self.assertEqual(env_candidate.schema_version, 2)
        self.assertEqual(env_candidate.contract_version, 1)
        self._preview_and_adopt(env_candidate.id, "environment_setup")

        material_task_id = self._create_task(
            "weekly_materials_generate",
            "materials",
            weekly_ai_service.MATERIALS,
        )
        _task, material_input = self._rows(material_task_id)
        content_json, _ = self._current_content()
        self.assertEqual(material_input.input_schema_version, 2)
        self.assertEqual(
            material_input.dependencies_json["_server_manifest"]["schema_version"],
            2,
        )
        material_projection, _, _ = self._project("weekly_materials_generate")
        c_handle, f_handle = self._assert_v2(
            material_projection,
            content_json,
            selectors,
            collective_text=SAVED_COLLECTIVE,
            focus_text=SAVED_FOCUS,
            expect_free_changed=True,
            expect_focus_changed=True,
        )
        manifest = material_input.dependencies_json["_server_manifest"]
        handles = manifest["handles"]
        self.assertEqual(
            material_input.payload_json["selection"]["outdoor_game_slots"][
                "collective_1"
            ]["source_handle"],
            c_handle,
        )
        self.assertEqual(
            material_input.payload_json["selection"]["focus_area"]["source_handle"],
            f_handle,
        )
        material_identity = material_projection.server_manifest["plan"]
        material_keys = {
            (item["daily_plan_id"], item["content_id"])
            for item in material_projection.dependencies["daily_sources"]
            if item.get("daily_plan_id") is not None
        }
        for value in (
            *content_json["outdoor_game_slots"].values(),
            content_json.get("focus_area"),
        ):
            if isinstance(value, Mapping) and value.get("source_kind") == "daily_plan":
                material_keys.add((value["daily_plan_id"], value["content_id"]))
        material_daily_contents = weekly_ai_sources.load_daily_contents(
            self.session, keys=material_keys
        )
        validated_material = inputs.validate_stored_weekly_input(
            "weekly_materials_generate",
            material_projection.payload,
            material_projection.dependencies,
            content_json,
            plan_identity=material_identity,
            daily_contents=material_daily_contents,
            input_schema_version=2,
        )
        self.assertEqual(
            validated_material.dependency_hash,
            material_projection.dependency_hash,
        )
        self.assertTrue(material_projection.dependencies["daily_sources"])
        dropped_dependencies = copy.deepcopy(material_projection.dependencies)
        dropped_dependencies["daily_sources"] = []
        dropped_payload = copy.deepcopy(material_projection.payload)
        dropped_payload["week_days"] = []
        self.assertNotEqual(
            inputs.dependency_hash(dropped_dependencies),
            material_projection.dependency_hash,
        )
        self._reject_stored(
            task_type="weekly_materials_generate",
            payload=dropped_payload,
            dependencies=dropped_dependencies,
            content_json=content_json,
            plan_identity=material_identity,
            daily_contents=material_daily_contents,
            input_schema_version=2,
        )
        quote1 = "益智区：拼图、棋类、卡片"
        quote2 = "建构区：积木、纸盒、小汽车"
        c_text = handles[c_handle]["focus_guidance"]
        f_text = handles[f_handle]["objectives"]
        start1 = c_text.index(quote1)
        start2 = f_text.index(quote2)
        self.assertGreater(start1, 0)
        self.assertGreater(start2, 0)
        candidate_value = {
            "items": [
                {
                    "text": quote1,
                    "origin": "extracted",
                    "evidence_refs": [
                        {
                            "source_handle": c_handle,
                            "field_path": "focus_guidance",
                            "start": start1,
                            "end": start1 + len(quote1),
                            "quote": quote1,
                        }
                    ],
                },
                {
                    "text": quote2,
                    "origin": "extracted",
                    "evidence_refs": [
                        {
                            "source_handle": f_handle,
                            "field_path": "objectives",
                            "start": start2,
                            "end": start2 + len(quote2),
                            "quote": quote2,
                        }
                    ],
                },
            ]
        }
        for bad in (
            {
                **copy.deepcopy(candidate_value),
                "items": [
                    {
                        **copy.deepcopy(candidate_value["items"][0]),
                        "evidence_refs": [
                            {
                                **candidate_value["items"][0]["evidence_refs"][0],
                                "quote": "观察反应",
                            }
                        ],
                    }
                ],
            },
            {
                **copy.deepcopy(candidate_value),
                "items": [
                    {
                        **copy.deepcopy(candidate_value["items"][0]),
                        "evidence_refs": [
                            {
                                **candidate_value["items"][0]["evidence_refs"][0],
                                "start": start1 + 1,
                                "end": start1 + 1 + len(quote1),
                            }
                        ],
                    }
                ],
            },
        ):
            with self.assertRaises(contracts.WeeklyAIContractError) as caught:
                contracts.parse_materials_candidate(
                    fake_candidate(bad), server_manifest=manifest
                )
            self.assertEqual(caught.exception.code, "WEEKLY_AI_OUTPUT_INVALID")

        material_claim, material_candidate, _ = self._claim_and_finalize(
            material_task_id, candidate_value
        )
        self.assertEqual(material_claim.payload["schema_version"], 1)
        self.assertEqual(material_candidate.schema_version, 2)
        self.assertEqual(material_candidate.contract_version, 2)
        self._preview_and_adopt(material_candidate.id, "materials")
        content_json, _ = self._current_content()
        self.assertEqual(content_json["materials"], f"{quote1}\n{quote2}")
        provenance = content_json["materials_provenance"]
        self.assertEqual(len(provenance["items"]), 2)
        for index, (quote, handle, field_path, start, kind, text) in enumerate(
            (
                (quote1, c_handle, "focus_guidance", start1, "weekly_morning_game", SAVED_COLLECTIVE),
                (quote2, f_handle, "objectives", start2, "weekly_post_group_game", SAVED_FOCUS),
            )
        ):
            item = provenance["items"][index]
            self.assertEqual(item["origin"], "extracted")
            self.assertEqual(len(item["evidence_refs"]), 1)
            ref = item["evidence_refs"][0]
            self.assertEqual(ref["source_handle"], handle)
            self.assertEqual(ref["field_path"], field_path)
            self.assertEqual(ref["start"], start)
            self.assertEqual(ref["end"], start + len(quote))
            self.assertEqual(ref["quote"], quote)
            source = ref["source"]
            self.assertEqual(source["kind"], kind)
            self.assertEqual(source["date"], DAY.isoformat())
            self.assertEqual(source[field_path][start : start + len(quote)], quote)
            if kind == "weekly_morning_game":
                self.assertEqual(source["daily_plan_id"], selectors["collective"]["daily_plan_id"])
                self.assertEqual(source["content_id"], selectors["collective"]["content_id"])
                self.assertEqual(source["name"], text["name"])
            else:
                self.assertEqual(source["daily_plan_id"], selectors["focus"]["daily_plan_id"])
                self.assertEqual(source["content_id"], selectors["focus"]["content_id"])
                self.assertEqual(source["area"], text["area"])
                self.assertEqual(source["name"], text["name"])
        self.assertEqual(
            provenance["basis"]["selected"]["outdoor_game_slots"]["collective_1"][
                "value"
            ]["shared_objectives"],
            SAVED_COLLECTIVE["shared_objectives"],
        )
        self.assertEqual(
            provenance["basis"]["selected"]["focus_area"]["value"]["objectives"],
            SAVED_FOCUS["objectives"],
        )
        self._validate_backup(self._copy_db("v2-flow.db"))

        bad_candidate = self._copy_db("bad-candidate-schema.db")
        connection = sqlite3.connect(str(bad_candidate))
        try:
            connection.execute(
                "UPDATE local_ai_candidates SET schema_version=1 WHERE id=?",
                (material_candidate.id,),
            )
            connection.commit()
        finally:
            connection.close()
        self._assert_backup_rejected(bad_candidate)

        bad_manifest = self._copy_db("bad-manifest-version.db")
        self._mutate_input_db(
            bad_manifest,
            "weekly_materials_generate",
            lambda deps: deps["_server_manifest"].__setitem__("schema_version", 1),
        )
        self._assert_backup_rejected(bad_manifest)

        bad_hash = self._copy_db("bad-recomputed-hash.db")
        self._mutate_input_db(
            bad_hash,
            "weekly_materials_generate",
            lambda deps: deps["selected"]["outdoor_game_slots"]["collective_1"][
                "value"
            ].__setitem__("name", "篡改名称"),
            recompute_hash=True,
        )
        self._assert_backup_rejected(bad_hash)

        dropped_day = self._copy_db("bad-dropped-daily-source.db")
        connection = sqlite3.connect(str(dropped_day))
        try:
            row = connection.execute(
                "SELECT i.id, i.dependencies_json, i.payload_json "
                "FROM local_ai_inputs i JOIN local_ai_tasks t ON t.input_id = i.id "
                "WHERE t.task_type = 'weekly_materials_generate' "
                "AND t.source_kind = 'weekly_plan' "
                "ORDER BY t.created_at DESC, t.id DESC LIMIT 1"
            ).fetchone()
            self.assertIsNotNone(row)
            dependencies = (
                json.loads(row[1]) if isinstance(row[1], str) else dict(row[1])
            )
            payload = json.loads(row[2]) if isinstance(row[2], str) else dict(row[2])
            self.assertTrue(dependencies["daily_sources"])
            dependencies["daily_sources"] = []
            payload["week_days"] = []
            connection.execute(
                "UPDATE local_ai_inputs SET dependencies_json=?, payload_json=?, "
                "dependency_hash=? WHERE id=?",
                (
                    json.dumps(dependencies, ensure_ascii=False),
                    json.dumps(payload, ensure_ascii=False),
                    inputs.dependency_hash(dependencies),
                    row[0],
                ),
            )
            connection.commit()
        finally:
            connection.close()
        self._assert_backup_rejected(dropped_day)

        # 二次改文字后旧 v2 领取必须暂停且不创建执行。
        stale_task_id = self._create_task(
            "weekly_environment_setup",
            "environment_setup",
            weekly_ai_service.COLUMNS,
        )
        _task, stale_input = self._rows(stale_task_id)
        self.assertEqual(stale_input.input_schema_version, 2)
        stale_hash = stale_input.dependency_hash
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "shared_objectives": "再次改目标",
                    }
                }
            }
        )
        current_projection, _, _ = self._project("weekly_environment_setup")
        self.assertEqual(current_projection.server_manifest["schema_version"], 2)
        self.assertNotEqual(current_projection.dependency_hash, stale_hash)
        self.assertIsNone(
            ai_task_service.claim_next(
                self.runtime, now=ai_task_service._now(), started_ticks=1
            )
        )
        self.session.expire_all()
        task = self.session.get(LocalAITask, stale_task_id)
        self.assertEqual(task.status, "paused")
        self.assertEqual(task.reason, "source_changed")
        self.assertEqual(
            self.session.query(LocalAIExecution)
            .filter(LocalAIExecution.task_id == stale_task_id)
            .count(),
            0,
        )
        self._validate_backup(self._copy_db("after-stale-edit.db"))

    def test_v2_rejects_wrong_version_kind_date_reference_original_and_hash(self) -> None:
        selectors = self._select_sources()
        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "name": "周稿改编游戏",
                        "shared_objectives": "周稿共同目标",
                        "guidance_points": "周稿安全指导",
                        "focus_guidance": "周稿重点指导",
                    }
                },
                "focus_area": {
                    "source_kind": "teacher_override",
                    "name": "周稿搭小桥",
                    "objectives": "周稿区域目标",
                },
            }
        )
        projection, raw, row = self._project("weekly_environment_setup")
        content_json = copy.deepcopy(row.content_json)
        daily_contents = self._daily_contents(content_json)
        self.assertEqual(projection.server_manifest["schema_version"], 2)
        plan_identity = projection.server_manifest["plan"]
        selection = projection.payload["selection"]
        c_handle = selection["outdoor_game_slots"]["collective_1"]["source_handle"]
        f_handle = selection["focus_area"]["source_handle"]
        self.assertTrue(c_handle.startswith("w"))
        self.assertTrue(f_handle.startswith("q"))
        self.assertEqual(selection["outdoor_game_slots"]["collective_1"]["origin"], "weekly_saved")
        self.assertEqual(selection["focus_area"]["origin"], "weekly_saved")
        self.assertEqual(selection["outdoor_game_slots"]["free_choice_1"]["origin"], "daily_plan")
        self.assertEqual(
            projection.server_manifest["handles"][c_handle]["kind"],
            "weekly_morning_game",
        )
        self.assertEqual(
            projection.server_manifest["handles"][f_handle]["kind"],
            "weekly_post_group_game",
        )
        validated = inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            projection.payload,
            projection.dependencies,
            row.content_json,
            plan_identity=plan_identity,
            daily_contents=daily_contents,
            input_schema_version=2,
        )
        self.assertEqual(validated.dependency_hash, projection.dependency_hash)
        self.assertEqual(validated.payload, projection.payload)

        # Outer version defaults to 1, so a v2 manifest is refused without it.
        with self.assertRaises(contracts.WeeklyAIContractError) as caught:
            inputs.validate_stored_weekly_input(
                "weekly_environment_setup",
                projection.payload,
                projection.dependencies,
                content_json,
                plan_identity=plan_identity,
                daily_contents=daily_contents,
            )
        self.assertEqual(caught.exception.code, "WEEKLY_AI_INPUT_INVALID")

        # 错版本 / bool / 缺可信历史行。
        for bad_version in (1, True, 3, "2", 2.0):
            with self.subTest(bad_version=bad_version):
                self._reject_stored(
                    task_type="weekly_environment_setup",
                    payload=projection.payload,
                    dependencies=projection.dependencies,
                    content_json=row.content_json,
                    plan_identity=plan_identity,
                    daily_contents=daily_contents,
                    input_schema_version=bad_version,
                )
        self._reject_stored(
            task_type="weekly_environment_setup",
            payload=projection.payload,
            dependencies=projection.dependencies,
            content_json=row.content_json,
            plan_identity=plan_identity,
            daily_contents=None,
            input_schema_version=2,
        )
        self._reject_stored(
            task_type="weekly_environment_setup",
            payload=projection.payload,
            dependencies=projection.dependencies,
            content_json=row.content_json,
            plan_identity=plan_identity,
            daily_contents={},
            input_schema_version=2,
        )
        for bad_kwargs in (
            {"input_schema_version": True},
            {"input_schema_version": 3},
        ):
            with self.subTest(project_kwargs=bad_kwargs):
                with self.assertRaises(contracts.WeeklyAIContractError):
                    inputs.project_weekly_input(
                        "weekly_environment_setup", raw, row.content_json, **bad_kwargs
                    )
        with self.assertRaises(contracts.WeeklyAIContractError):
            inputs.project_weekly_input(
                "weekly_games_select",
                raw,
                row.content_json,
                input_schema_version=2,
            )

        def base_deps():
            return copy.deepcopy(projection.dependencies)

        manifest_mismatch = base_deps()
        manifest_mismatch["_server_manifest"]["schema_version"] = 1
        manifest_bool = base_deps()
        manifest_bool["_server_manifest"]["schema_version"] = True

        wrong_kind = base_deps()
        wrong_kind["_server_manifest"]["handles"][c_handle]["kind"] = "morning_game"
        wrong_prefix = base_deps()
        wrong_prefix["_server_manifest"]["handles"][f_handle]["kind"] = (
            "weekly_morning_game"
        )
        wrong_date = base_deps()
        wrong_date["_server_manifest"]["handles"][c_handle]["date"] = "2026-09-09"
        wrong_hash = base_deps()
        wrong_hash["_server_manifest"]["handles"][c_handle]["content_hash"] = (
            "f" * 64
        )
        wrong_reference = base_deps()
        wrong_reference["_server_manifest"]["handles"][c_handle]["group_id"] = (
            "other-group"
        )
        wrong_target = base_deps()
        wrong_target["_server_manifest"]["handles"][c_handle]["group_kind"] = (
            "free_choice"
        )
        wrong_handle_text = base_deps()
        wrong_handle_text["_server_manifest"]["handles"][c_handle][
            "shared_objectives"
        ] = "伪造目标"
        wrong_selected = base_deps()
        wrong_selected["selected"]["outdoor_game_slots"]["collective_1"]["value"][
            "shared_objectives"
        ] = "篡改目标"

        for name, dependencies in (
            ("manifest_mismatch", manifest_mismatch),
            ("manifest_bool", manifest_bool),
            ("wrong_kind", wrong_kind),
            ("wrong_prefix", wrong_prefix),
            ("wrong_date", wrong_date),
            ("wrong_hash", wrong_hash),
            ("wrong_reference", wrong_reference),
            ("wrong_target", wrong_target),
            ("wrong_handle_text", wrong_handle_text),
            ("wrong_selected", wrong_selected),
        ):
            with self.subTest(case=name):
                self._reject_stored(
                    task_type="weekly_environment_setup",
                    payload=projection.payload,
                    dependencies=dependencies,
                    content_json=row.content_json,
                    plan_identity=plan_identity,
                    daily_contents=daily_contents,
                    input_schema_version=2,
                )
        # Recomputing the business hash must not make a tampered projection valid.
        self.assertNotEqual(
            inputs.dependency_hash(wrong_selected), projection.dependency_hash
        )

        wrong_original = copy.deepcopy(daily_contents)
        key = (
            selectors["collective"]["daily_plan_id"],
            selectors["collective"]["content_id"],
        )
        group = next(
            group
            for group in wrong_original[key]["adopted"]["morning_games"]
            if group["group_kind"] == "collective"
        )
        group["shared_objectives"] = "篡改日原文"
        self._reject_stored(
            task_type="weekly_environment_setup",
            payload=projection.payload,
            dependencies=projection.dependencies,
            content_json=row.content_json,
            plan_identity=plan_identity,
            daily_contents=wrong_original,
            input_schema_version=2,
        )
        wrong_original_rehashed = copy.deepcopy(wrong_original)
        wrong_original_rehashed[key]["hash"] = _digest(
            wrong_original_rehashed[key]["adopted"]
        )
        self._reject_stored(
            task_type="weekly_environment_setup",
            payload=projection.payload,
            dependencies=projection.dependencies,
            content_json=row.content_json,
            plan_identity=plan_identity,
            daily_contents=wrong_original_rehashed,
            input_schema_version=2,
        )

        materials_projection, _, _ = self._project("weekly_materials_generate")
        material_manifest = materials_projection.dependencies["_server_manifest"]
        material_selection = materials_projection.payload["selection"]
        material_handle = material_selection["outdoor_game_slots"]["collective_1"][
            "source_handle"
        ]
        valid_item = {
            "items": [
                {
                    "text": "周稿",
                    "origin": "extracted",
                    "evidence_refs": [
                        {
                            "source_handle": material_handle,
                            "field_path": "shared_objectives",
                            "start": 0,
                            "end": 2,
                            "quote": "周稿",
                        }
                    ],
                }
            ]
        }
        parsed = contracts.parse_materials_candidate(
            fake_candidate(valid_item), server_manifest=material_manifest
        )
        self.assertEqual(parsed["items"][0]["evidence_refs"][0]["quote"], "周稿")
        for bad_item in (
            {
                "items": [
                    {
                        **valid_item["items"][0],
                        "evidence_refs": [
                            {
                                **valid_item["items"][0]["evidence_refs"][0],
                                "quote": "听信号",
                            }
                        ],
                    }
                ]
            },
            {
                "items": [
                    {
                        **valid_item["items"][0],
                        "evidence_refs": [
                            {
                                **valid_item["items"][0]["evidence_refs"][0],
                                "start": 1,
                                "end": 3,
                            }
                        ],
                    }
                ]
            },
            {
                "items": [
                    {
                        **valid_item["items"][0],
                        "evidence_refs": [
                            {
                                **valid_item["items"][0]["evidence_refs"][0],
                                "field_path": "area",
                            }
                        ],
                    }
                ]
            },
        ):
            with self.assertRaises(contracts.WeeklyAIContractError) as caught:
                contracts.parse_materials_candidate(
                    fake_candidate(bad_item), server_manifest=material_manifest
                )
            self.assertEqual(caught.exception.code, "WEEKLY_AI_OUTPUT_INVALID")

    def test_whitespace_only_override_stays_v1_and_forced_v1_is_historical(self) -> None:
        self._select_sources()
        for whitespace_value in (None, "   "):
            with self.subTest(value=whitespace_value):
                self._save(
                    {
                        "outdoor_game_slots": {
                            "free_choice_1": {
                                "source_kind": "teacher_override",
                                "shared_objectives": whitespace_value,
                            }
                        }
                    }
                )
                env = self._project("weekly_environment_setup")[0]
                materials = self._project("weekly_materials_generate")[0]
                self._assert_v1(env)
                self._assert_v1(materials)
                self.assertEqual(
                    env.server_manifest["handles"][
                        env.payload["selection"]["outdoor_game_slots"][
                            "free_choice_1"
                        ]["source_handle"]
                    ]["kind"],
                    "morning_game",
                )
                content_json, _ = self._current_content()
                daily_contents = self._daily_contents(content_json)
                validated = inputs.validate_stored_weekly_input(
                    "weekly_environment_setup",
                    env.payload,
                    env.dependencies,
                    content_json,
                    plan_identity=env.server_manifest["plan"],
                    daily_contents=daily_contents,
                    input_schema_version=1,
                )
                self.assertEqual(validated.dependency_hash, env.dependency_hash)
                self.assertEqual(
                    env.dependencies["selected"]["outdoor_game_slots"][
                        "free_choice_1"
                    ]["value"]["shared_objectives"],
                    "",
                )

        self._save(
            {
                "outdoor_game_slots": {
                    "collective_1": {
                        "source_kind": "teacher_override",
                        "shared_objectives": "周稿新目标",
                    }
                }
            }
        )
        auto_v2, raw, row = self._project("weekly_environment_setup")
        self.assertEqual(auto_v2.server_manifest["schema_version"], 2)
        forced_v1, _, _ = self._project(
            "weekly_environment_setup", input_schema_version=1
        )
        content_json, _ = self._current_content()
        daily_contents = self._daily_contents(content_json)
        self._assert_v1(forced_v1, changed_collective=True)
        self.assertEqual(
            forced_v1.dependencies["selected"]["outdoor_game_slots"][
                "collective_1"
            ]["value"]["shared_objectives"],
            "听信号",
        )
        self.assertEqual(
            forced_v1.payload["selection"]["outdoor_game_slots"]["collective_1"][
                "origin"
            ],
            "daily_plan",
        )
        validated_v1 = inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            forced_v1.payload,
            forced_v1.dependencies,
            row.content_json,
            plan_identity=forced_v1.server_manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=1,
        )
        self.assertEqual(validated_v1.dependency_hash, forced_v1.dependency_hash)
        self._reject_stored(
            task_type="weekly_environment_setup",
            payload=forced_v1.payload,
            dependencies=forced_v1.dependencies,
            content_json=row.content_json,
            plan_identity=forced_v1.server_manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=2,
        )
        validated_v2 = inputs.validate_stored_weekly_input(
            "weekly_environment_setup",
            auto_v2.payload,
            auto_v2.dependencies,
            row.content_json,
            plan_identity=auto_v2.server_manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=2,
        )
        self.assertEqual(validated_v2.dependency_hash, auto_v2.dependency_hash)
        self._reject_stored(
            task_type="weekly_environment_setup",
            payload=auto_v2.payload,
            dependencies=auto_v2.dependencies,
            content_json=row.content_json,
            plan_identity=auto_v2.server_manifest["plan"],
            daily_contents=daily_contents,
            input_schema_version=1,
        )


if __name__ == "__main__":
    unittest.main()
