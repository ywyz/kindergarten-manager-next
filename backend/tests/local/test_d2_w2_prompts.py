"""D2 W2 personal prompt service: version, accept/reject/adapt and receipts.

Real temp SQLite through ``LocalRuntime`` (which also runs the package bundle
sync) and a real local Uvicorn server via the standard-library client. No
whole-path mock; the only fault injection is a single ``_store_receipt`` point
and asserts its error propagates without a half-written version.

Scope: three daily tasks, read-only GET, empty strings / 8000 limit, exact
field map, r2-accept while r3 published, reject exact revision, required
contract upgrade (no personal overwrite, new field prefill, removed field
orphaned, explicit adapt), repeated contract evolution (latest-wins orphaned),
receipt priority / cross-domain conflict, commit-failure rollback and request
protection.
"""

from __future__ import annotations

import json
import unittest
import uuid
from unittest import mock

from app.local import ai_task_service, prompt_bundles, prompt_service
from app.local.errors import LocalError, LocalStorageError
from app.local.models import LocalPersonalPromptHead, LocalPromptBundle
from app.local.prompt_bundles import PROMPT_BUNDLE_MANIFEST, REGISTERED_TASK_TYPES
from app.local.runtime import LocalRuntime
from app.local.tx import begin_immediate
from tests.local.support import (
    LocalTestCase,
    initialize_body,
    query_rows,
    query_scalar,
)

TASKS = (
    "daily_lesson_split",
    "daily_process_adapt",
    "daily_other_activities",
    "daily_reflection_generate",
)


def _task_bundle(task_type: str) -> dict:
    """The current package bundle (highest contract/default) for tests."""
    return max(
        (b for b in PROMPT_BUNDLE_MANIFEST if b["task_type"] == task_type),
        key=lambda b: (b["contract_version"], b["default_revision"]),
    )


def _bundle_at(task_type: str, contract: int, default: int) -> dict:
    return next(
        b
        for b in PROMPT_BUNDLE_MANIFEST
        if b["task_type"] == task_type
        and b["contract_version"] == contract
        and b["default_revision"] == default
    )


def make_bundle(
    task_type: str,
    contract: int,
    default: int,
    *,
    text: dict | None = None,
    drop_fields: tuple[str, ...] = (),
    keep_fields: tuple[str, ...] | None = None,
) -> dict:
    """A synthetic bundle: same schema/field-set unless fields are changed.

    ``text`` overrides default guidance text; ``drop_fields``/``keep_fields``
    change the guidance field set (only allowed across contract versions).
    """
    base = _task_bundle(task_type)
    guidance = dict(base["guidance_defaults_json"])
    if keep_fields is not None:
        guidance = {key: guidance[key] for key in keep_fields}
    for key in drop_fields:
        guidance.pop(key, None)
    if text:
        guidance.update(text)
    return {
        "task_type": task_type,
        "contract_version": contract,
        "default_revision": default,
        "input_schema_json": base["input_schema_json"],
        "output_schema_json": base["output_schema_json"],
        "guidance_defaults_json": guidance,
    }


class PromptCase(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = self.make_runtime()
        self.db = self.runtime.db_path
        self.initialize_profile()

    def http_client(self):
        if getattr(self, "_client", None) is None:
            self._client = self.start_server(self.runtime).client()
        return self._client

    def initialize_profile(self) -> None:
        from app.local import profile_service
        from app.local.normalize import normalize_initialization
        from tests.local.support import initialize_body

        session = self.runtime.session()
        try:
            profile_service.initialize(
                session, normalize_initialization(**initialize_body())
            )
        finally:
            session.close()

    def session(self):
        return self.runtime.session()

    def sync(self, bundles) -> dict:
        session = self.session()
        try:
            return prompt_bundles.sync_prompt_bundles(session, bundles)
        finally:
            session.close()

    def revision_of(self, task_type: str) -> int:
        return query_scalar(
            self.db,
            "SELECT current_revision FROM local_personal_prompt_heads "
            "WHERE task_type = ?",
            (task_type,),
        )

    def prompt(self, task_type: str) -> dict:
        session = self.session()
        try:
            return prompt_service.get_prompt(session, task_type=task_type)
        finally:
            session.close()

    def edit(self, task_type: str, guidance: dict, *, expected, contract, request_id=None):
        session = self.session()
        try:
            return prompt_service.save_prompt(
                session,
                task_type=task_type,
                expected_personal_revision=expected,
                contract_version=contract,
                guidance=guidance,
                request_id=request_id or str(uuid.uuid4()),
            )
        finally:
            session.close()


class PromptReadTests(PromptCase):
    def test_list_all_four_daily_tasks_and_no_version_bump(self):
        before = query_scalar(
            self.db, "SELECT count(*) FROM local_personal_prompt_versions"
        )
        session = self.session()
        try:
            out = prompt_service.list_prompts(session)
        finally:
            session.close()
        self.assertEqual([item["task_type"] for item in out["items"]], list(TASKS))
        self.assertEqual(
            query_scalar(
                self.db, "SELECT count(*) FROM local_personal_prompt_versions"
            ),
            before,
        )
        self.assertIn("daily_reflection_generate", [item["task_type"] for item in out["items"]])

    def test_reflection_prompt_is_editable(self):
        out = self.prompt("daily_reflection_generate")
        guidance = dict(out["guidance"])
        guidance["reflection"] = "教师自定义反思指导"
        edited = self.edit(
            "daily_reflection_generate",
            guidance,
            expected=out["personal_revision"],
            contract=out["contract_version"],
        )
        self.assertEqual(edited["guidance"]["reflection"], "教师自定义反思指导")
        self.assertEqual([field["key"] for field in edited["fields"]], ["reflection"])

    def test_scope_all_skips_missing_optional_head_but_keeps_daily_gate(self):
        profile_id = query_scalar(self.db, "SELECT id FROM local_profile")
        session = self.session()
        try:
            begin_immediate(session)
            optional = session.get(
                LocalPersonalPromptHead, (profile_id, "weekly_games_select")
            )
            session.delete(optional)
            session.commit()
            all_items = prompt_service.list_prompts(session, scope="all")
            task_types = {item["task_type"] for item in all_items["items"]}
            self.assertNotIn("weekly_games_select", task_types)
            self.assertIn("daily_reflection_generate", task_types)
            self.assertIn("listening_goal_suggest", task_types)
            begin_immediate(session)
            daily = session.get(
                LocalPersonalPromptHead, (profile_id, "daily_lesson_split")
            )
            session.delete(daily)
            session.commit()
            with self.assertRaises(LocalStorageError):
                prompt_service.list_prompts(session, scope="all")
        finally:
            session.close()

    def test_scope_all_lists_every_registered_task_without_writes(self):
        before = query_scalar(
            self.db, "SELECT count(*) FROM local_personal_prompt_versions"
        )
        session = self.session()
        try:
            daily = prompt_service.list_prompts(session)
            all_items = prompt_service.list_prompts(session, scope="all")
        finally:
            session.close()
        self.assertEqual([item["task_type"] for item in daily["items"]], list(TASKS))
        self.assertEqual(
            [item["task_type"] for item in all_items["items"]],
            list(REGISTERED_TASK_TYPES),
        )
        required = {
            "daily_reflection_generate",
            "game_observation_generate",
            "game_observation_rewrite",
            "weekly_games_select",
            "weekly_key_week_focus",
            "weekly_environment_setup",
            "weekly_habit_culture",
            "weekly_home_cooperation",
            "weekly_materials_generate",
            "listening_note_draft",
            "listening_domain_evaluate",
            "listening_group_notes",
            "listening_goal_suggest",
            "curriculum_split",
            "curriculum_review",
            "curriculum_edit",
            "class_game_config_extract",
            "directional_revision",
        }
        self.assertTrue(required.issubset({item["task_type"] for item in all_items["items"]}))
        self.assertEqual(
            query_scalar(
                self.db, "SELECT count(*) FROM local_personal_prompt_versions"
            ),
            before,
        )
        session = self.session()
        try:
            with self.assertRaises(LocalError) as ctx:
                prompt_service.list_prompts(session, scope="unknown")
        finally:
            session.close()
        self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")

    def test_registered_module_prompts_edit_and_drive_current_task_prompt(self):
        task_types = (
            "weekly_games_select",
            "weekly_materials_generate",
            "listening_note_draft",
            "listening_domain_evaluate",
            "listening_group_notes",
            "listening_goal_suggest",
            "game_observation_generate",
            "game_observation_rewrite",
            "curriculum_split",
            "curriculum_review",
            "curriculum_edit",
            "daily_reflection_generate",
        )
        profile_id = query_scalar(self.db, "SELECT id FROM local_profile")
        session = self.session()
        try:
            for task_type in task_types:
                out = prompt_service.get_prompt(session, task_type=task_type)
                guidance = dict(out["guidance"])
                key = next(iter(guidance))
                guidance[key] = f"教师自定义-{task_type}"
                edited = prompt_service.save_prompt(
                    session,
                    task_type=task_type,
                    expected_personal_revision=out["personal_revision"],
                    contract_version=out["contract_version"],
                    guidance=guidance,
                    request_id=str(uuid.uuid4()),
                )
                self.assertEqual(edited["guidance"][key], f"教师自定义-{task_type}")
                reread = prompt_service.get_prompt(session, task_type=task_type)
                self.assertEqual(reread["guidance"][key], f"教师自定义-{task_type}")
                _head, current = ai_task_service._current_prompt(
                    session, profile_id, task_type
                )
                self.assertIsNotNone(current)
                self.assertEqual(
                    current.guidance_json[key], f"教师自定义-{task_type}"
                )
        finally:
            session.close()

    def test_initial_seed_keeps_remote_identity_and_reflection_r2(self):
        seed = prompt_bundles.initial_prompt_seed()
        self.assertEqual(seed["daily_lesson_split"]["contract_version"], 2)
        self.assertEqual(seed["daily_lesson_split"]["default_revision"], 1)
        self.assertEqual(seed["daily_process_adapt"]["contract_version"], 3)
        self.assertEqual(seed["daily_process_adapt"]["default_revision"], 1)
        self.assertEqual(seed["daily_other_activities"]["default_revision"], 3)
        # r3 only changes the reflection wording/voice; r1/r2 stay frozen.
        self.assertEqual(seed["daily_reflection_generate"]["default_revision"], 3)
        self.assertEqual(seed["game_observation_generate"]["default_revision"], 3)
        self.assertEqual(seed["game_observation_rewrite"]["default_revision"], 3)
        self.assertIn(
            "可编辑候选",
            seed["game_observation_generate"]["guidance"]["observation_process"],
        )
        self.assertIn(
            "不冒充录音",
            seed["game_observation_generate"]["guidance"]["observation_process"],
        )
        reflection = seed["daily_reflection_generate"]["guidance"]["reflection"]
        self.assertIn("100～200", reflection)
        self.assertIn("实施材料", reflection)

    def test_historical_other_activities_r2_content_and_digest_are_accepted(self):
        old_guidance = dict(prompt_bundles._OTHER_GUIDANCE_R2)
        old_guidance["afternoon_outdoor"] = old_guidance[
            "afternoon_outdoor"
        ].replace("不虚构", "不伪造")
        session = self.session()
        try:
            row = session.get(LocalPromptBundle, ("daily_other_activities", 1, 2))
            self.assertIsNotNone(row)
            digest = prompt_bundles.bundle_hash(
                row.input_schema_json,
                row.output_schema_json,
                old_guidance,
            )
            self.assertIn(
                digest,
                prompt_bundles.HISTORICAL_BUNDLE_HASHES[
                    ("daily_other_activities", 1, 2)
                ],
            )
            row.guidance_defaults_json = old_guidance
            row.bundle_hash = digest
            session.commit()
        finally:
            session.close()
        self.sync(PROMPT_BUNDLE_MANIFEST)
        row = query_rows(
            self.db,
            "SELECT guidance_defaults_json, bundle_hash FROM local_prompt_bundles "
            "WHERE task_type='daily_other_activities' AND contract_version=1 "
            "AND default_revision=2",
        )[0]
        guidance = (
            row["guidance_defaults_json"]
            if isinstance(row["guidance_defaults_json"], dict)
            else __import__("json").loads(row["guidance_defaults_json"])
        )
        self.assertEqual(guidance["afternoon_outdoor"], old_guidance["afternoon_outdoor"])
        self.assertEqual(
            row["bundle_hash"],
            next(
                iter(
                    prompt_bundles.HISTORICAL_BUNDLE_HASHES[
                        ("daily_other_activities", 1, 2)
                    ]
                )
            ),
        )

    def test_historical_digest_on_tampered_content_is_rejected(self):
        session = self.session()
        try:
            row = session.get(LocalPromptBundle, ("daily_other_activities", 1, 2))
            self.assertIsNotNone(row)
            guidance = dict(row.guidance_defaults_json)
            guidance["morning_games"] = "被篡改的晨间游戏文字"
            row.guidance_defaults_json = guidance
            # Copy the known historical digest without matching its content.
            row.bundle_hash = next(
                iter(
                    prompt_bundles.HISTORICAL_BUNDLE_HASHES[
                        ("daily_other_activities", 1, 2)
                    ]
                )
            )
            session.commit()
        finally:
            session.close()
        with self.assertRaises(LocalError) as ctx:
            self.sync(PROMPT_BUNDLE_MANIFEST)
        self.assertEqual(ctx.exception.code, "PROMPT_BUNDLE_CONFLICT")

    def test_other_activities_arbitrary_hash_still_conflicts(self):
        session = self.session()
        try:
            row = session.get(LocalPromptBundle, ("daily_other_activities", 1, 2))
            self.assertIsNotNone(row)
            row.bundle_hash = "0" * 64
            session.commit()
        finally:
            session.close()
        with self.assertRaises(LocalError) as ctx:
            self.sync(PROMPT_BUNDLE_MANIFEST)
        self.assertEqual(ctx.exception.code, "PROMPT_BUNDLE_CONFLICT")

    def test_historical_weekly_materials_fa9d342_digest_is_accepted(self):
        bundle = next(
            item
            for item in PROMPT_BUNDLE_MANIFEST
            if item["task_type"] == "weekly_materials_generate"
        )
        old_guidance = dict(bundle["guidance_defaults_json"])
        old_guidance["instructions"] = (
            old_guidance["instructions"]
            + "当 selection.focus_area 为 null 时，所有 items 都必须是 "
            "origin=suggested 且 evidence_refs=[]；只能依据 grade、weekly_context、"
            "theme、suggestion_context 和已保存的可靠已选上下文设计材料，"
            "不得输出 source_handle 或声称来自原文。"
        )
        digest = prompt_bundles.bundle_hash(
            bundle["input_schema_json"],
            bundle["output_schema_json"],
            old_guidance,
        )
        self.assertIn(
            digest,
            prompt_bundles.HISTORICAL_BUNDLE_HASHES[
                ("weekly_materials_generate", 2, 1)
            ],
        )
        session = self.session()
        try:
            row = session.get(LocalPromptBundle, ("weekly_materials_generate", 2, 1))
            self.assertIsNotNone(row)
            row.guidance_defaults_json = old_guidance
            row.bundle_hash = digest
            session.commit()
        finally:
            session.close()
        self.sync(PROMPT_BUNDLE_MANIFEST)
        row = query_rows(
            self.db,
            "SELECT guidance_defaults_json, bundle_hash FROM local_prompt_bundles "
            "WHERE task_type='weekly_materials_generate' AND contract_version=2 "
            "AND default_revision=1",
        )[0]
        guidance = (
            row["guidance_defaults_json"]
            if isinstance(row["guidance_defaults_json"], dict)
            else __import__("json").loads(row["guidance_defaults_json"])
        )
        self.assertEqual(guidance["instructions"], old_guidance["instructions"])
        self.assertEqual(row["bundle_hash"], digest)
    def test_historical_weekly_materials_digest_on_tampered_content_is_rejected(self):
        digest = next(
            iter(
                prompt_bundles.HISTORICAL_BUNDLE_HASHES[
                    ("weekly_materials_generate", 2, 1)
                ]
            )
        )
        session = self.session()
        try:
            row = session.get(LocalPromptBundle, ("weekly_materials_generate", 2, 1))
            self.assertIsNotNone(row)
            guidance = dict(row.guidance_defaults_json)
            guidance["instructions"] = "被篡改的材料说明"
            row.guidance_defaults_json = guidance
            row.bundle_hash = digest
            session.commit()
        finally:
            session.close()
        with self.assertRaises(LocalError) as ctx:
            self.sync(PROMPT_BUNDLE_MANIFEST)
        self.assertEqual(ctx.exception.code, "PROMPT_BUNDLE_CONFLICT")
    def test_get_prompt_is_read_only(self):
        out = self.prompt("daily_lesson_split")
        self.assertEqual(out["personal_revision"], 1)
        self.assertEqual(out["contract_version"], 2)
        self.assertFalse(out["adaptation_required"])
        self.assertEqual(
            sorted(out["guidance"].keys()),
            sorted(_task_bundle("daily_lesson_split")["guidance_defaults_json"]),
        )
        self.assertEqual(
            [field["key"] for field in out["fields"]],
            list(_task_bundle("daily_lesson_split")["guidance_defaults_json"]),
        )

    def test_get_default_bundle_and_missing_404(self):
        session = self.session()
        try:
            out = prompt_service.get_default(
                session,
                task_type="daily_process_adapt",
                contract_version=1,
                default_revision=1,
            )
            self.assertEqual(out["guidance"]["process"], _bundle_at("daily_process_adapt", 1, 1)["guidance_defaults_json"]["process"])
            with self.assertRaises(LocalError) as ctx:
                prompt_service.get_default(
                    session,
                    task_type="daily_process_adapt",
                    contract_version=9,
                    default_revision=1,
                )
            self.assertEqual(ctx.exception.code, "AI_NOT_FOUND")
        finally:
            session.close()

    def test_unknown_task_and_strict_integers_rejected(self):
        session = self.session()
        try:
            with self.assertRaises(LocalError) as ctx:
                prompt_service.get_prompt(session, task_type="weekly_columns")
            self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")
            with self.assertRaises(LocalError):
                prompt_service.get_default(
                    session,
                    task_type="daily_lesson_split",
                    contract_version=True,
                    default_revision=1,
                )
        finally:
            session.close()


class PromptEditTests(PromptCase):
    def test_edit_bumps_and_empty_strings_allowed(self):
        guidance = dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"])
        guidance["theme"] = ""
        out = self.edit(
            "daily_lesson_split", guidance, expected=1, contract=2
        )
        self.assertEqual(out["personal_revision"], 2)
        self.assertEqual(out["guidance"]["theme"], "")
        self.assertEqual(self.revision_of("daily_lesson_split"), 2)
        # Same content again is a no-op (no bump).
        same = self.edit("daily_lesson_split", guidance, expected=2, contract=2)
        self.assertEqual(same["personal_revision"], 2)

    def test_8000_boundary_and_missing_or_unknown_field(self):
        guidance = dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"])
        guidance["process"] = "x" * 8000
        out = self.edit("daily_lesson_split", guidance, expected=1, contract=2)
        self.assertEqual(len(out["guidance"]["process"]), 8000)

        too_long = dict(guidance)
        too_long["process"] = "x" * 8001
        with self.assertRaises(LocalError) as ctx:
            self.edit("daily_lesson_split", too_long, expected=2, contract=2)
        self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")

        missing = dict(guidance)
        missing.pop("theme")
        with self.assertRaises(LocalError):
            self.edit("daily_lesson_split", missing, expected=2, contract=2)
        extra = dict(guidance)
        extra["reflection"] = "x"
        with self.assertRaises(LocalError):
            self.edit("daily_lesson_split", extra, expected=2, contract=2)

    def test_stale_expected_revision_conflict(self):
        guidance = dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"])
        guidance["theme"] = "新主题"
        with self.assertRaises(LocalError) as ctx:
            self.edit("daily_lesson_split", guidance, expected=5, contract=2)
        self.assertEqual(ctx.exception.code, "PROMPT_VERSION_CONFLICT")
        self.assertEqual(ctx.exception.details["personal_revision"], 1)


    def test_local_weekly_column_instructions_preserve_bundle(self):
        task_types = (
            "weekly_key_week_focus",
            "weekly_environment_setup",
            "weekly_habit_culture",
            "weekly_home_cooperation",
        )
        profile_id = query_scalar(self.db, "SELECT id FROM local_profile")
        session = self.session()
        try:
            for task_type in task_types:
                out = prompt_service.get_prompt(session, task_type=task_type)
                self.assertEqual(out["guidance"]["instructions"], "")
                self.assertTrue(
                    any(
                        field["key"] == "instructions"
                        and field["default_text"] == ""
                        for field in out["fields"]
                    )
                )
                bundle = session.get(
                    LocalPromptBundle,
                    (
                        task_type,
                        out["contract_version"],
                        out["based_default_revision"],
                    ),
                )
                self.assertIsNotNone(bundle)
                before_guidance = dict(bundle.guidance_defaults_json)
                before_hash = bundle.bundle_hash
                self.assertNotIn("instructions", before_guidance)
                guidance = dict(out["guidance"])
                guidance["instructions"] = f"本地补充-{task_type}"
                edited = prompt_service.save_prompt(
                    session,
                    task_type=task_type,
                    expected_personal_revision=out["personal_revision"],
                    contract_version=out["contract_version"],
                    guidance=guidance,
                    request_id=str(uuid.uuid4()),
                )
                self.assertEqual(
                    edited["guidance"]["instructions"], f"本地补充-{task_type}"
                )
                reread = prompt_service.get_prompt(session, task_type=task_type)
                self.assertEqual(
                    reread["guidance"]["instructions"], f"本地补充-{task_type}"
                )
                _head, current = ai_task_service._current_prompt(
                    session, profile_id, task_type
                )
                self.assertEqual(
                    current.guidance_json["instructions"],
                    f"本地补充-{task_type}",
                )
                session.refresh(bundle)
                self.assertEqual(dict(bundle.guidance_defaults_json), before_guidance)
                self.assertEqual(bundle.bundle_hash, before_hash)
                self.assertEqual(
                    prompt_bundles.bundle_hash(
                        bundle.input_schema_json,
                        bundle.output_schema_json,
                        bundle.guidance_defaults_json,
                    ),
                    before_hash,
                )
                self.assertEqual(reread["guidance"]["target"], before_guidance["target"])
        finally:
            session.close()
class PromptAcceptRejectTests(PromptCase):
    def test_accept_default_clears_local_weekly_instruction(self):
        out = self.prompt("weekly_key_week_focus")
        guidance = dict(out["guidance"])
        guidance["instructions"] = "教师先写的本地补充"
        edited = self.edit(
            "weekly_key_week_focus",
            guidance,
            expected=out["personal_revision"],
            contract=out["contract_version"],
        )
        default_session = self.session()
        try:
            default = prompt_service.get_default(
                default_session,
                task_type="weekly_key_week_focus",
                contract_version=out["required_contract_version"],
                default_revision=out["latest_default_revision"],
            )
        finally:
            default_session.close()
        self.assertEqual(default["guidance"]["instructions"], "")
        self.assertTrue(
            any(field["key"] == "instructions" for field in default["fields"])
        )
        session = self.session()
        try:
            accepted = prompt_service.accept_default(
                session,
                task_type="weekly_key_week_focus",
                expected_personal_revision=edited["personal_revision"],
                target_contract_version=out["required_contract_version"],
                target_default_revision=out["latest_default_revision"],
                selected_fields=["instructions"],
                request_id=str(uuid.uuid4()),
            )
            self.assertEqual(accepted["guidance"]["instructions"], "")
            reread = prompt_service.get_prompt(
                session, task_type="weekly_key_week_focus"
            )
            self.assertEqual(reread["guidance"]["instructions"], "")
        finally:
            session.close()

    def test_accept_r2_while_r5_published_only_selected_fields(self):
        # Keep a custom process in the personal version, then accept only the
        # r2 theme while r5 is the current default. The unselected process must
        # survive and r5 stays pending.
        custom = dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"])
        custom["process"] = "教师自定义过程\n不得被默认覆盖"
        custom["theme"] = "教师自定义主题"
        self.edit("daily_lesson_split", custom, expected=1, contract=2)
        self.sync(
            [make_bundle("daily_lesson_split", 2, 5, text={"theme": "r5 主题"})]
        )
        out = self.prompt("daily_lesson_split")
        self.assertEqual(out["latest_default_revision"], 5)
        self.assertEqual(out["personal_revision"], 2)
        session = self.session()
        try:
            accepted = prompt_service.accept_default(
                session,
                task_type="daily_lesson_split",
                expected_personal_revision=2,
                target_contract_version=2,
                target_default_revision=1,
                selected_fields=["theme"],
                request_id=str(uuid.uuid4()),
            )
        finally:
            session.close()
        r2 = _bundle_at("daily_lesson_split", 2, 1)["guidance_defaults_json"]
        self.assertEqual(accepted["guidance"]["theme"], r2["theme"])
        self.assertEqual(accepted["based_default_revision"], 1)
        self.assertEqual(accepted["personal_revision"], 3)
        # r5 is still pending: the later default is neither applied nor rejected.
        self.assertEqual(accepted["latest_default_revision"], 5)
        self.assertIsNone(accepted["rejected_default_revision"])
        self.assertEqual(accepted["guidance"]["process"], custom["process"])

    def test_accept_empty_selected_fields_and_bad_field_rejected(self):
        session = self.session()
        try:
            with self.assertRaises(LocalError):
                prompt_service.accept_default(
                    session,
                    task_type="daily_lesson_split",
                    expected_personal_revision=1,
                    target_contract_version=1,
                    target_default_revision=2,
                    selected_fields=[],
                    request_id=str(uuid.uuid4()),
                )
            with self.assertRaises(LocalError):
                prompt_service.accept_default(
                    session,
                    task_type="daily_lesson_split",
                    expected_personal_revision=1,
                    target_contract_version=1,
                    target_default_revision=2,
                    selected_fields=["theme", "theme"],
                    request_id=str(uuid.uuid4()),
                )
            with self.assertRaises(LocalError):
                prompt_service.accept_default(
                    session,
                    task_type="daily_lesson_split",
                    expected_personal_revision=1,
                    target_contract_version=1,
                    target_default_revision=2,
                    selected_fields=["nope"],
                    request_id=str(uuid.uuid4()),
                )
        finally:
            session.close()

    def test_reject_records_exact_revision_and_is_idempotent(self):
        self.sync([make_bundle("daily_lesson_split", 2, 10, text={"theme": "r10"})])
        session = self.session()
        try:
            rejected = prompt_service.reject_default(
                session,
                task_type="daily_lesson_split",
                expected_personal_revision=1,
                target_contract_version=2,
                target_default_revision=10,
                request_id=str(uuid.uuid4()),
            )
            self.assertEqual(rejected["rejected_default_revision"], 10)
            self.assertEqual(rejected["personal_revision"], 2)
            self.assertEqual(
                rejected["guidance"]["theme"],
                _task_bundle("daily_lesson_split")["guidance_defaults_json"]["theme"],
            )
            # Rejecting the same revision again is a no-op.
            again = prompt_service.reject_default(
                session,
                task_type="daily_lesson_split",
                expected_personal_revision=2,
                target_contract_version=2,
                target_default_revision=10,
                request_id=str(uuid.uuid4()),
            )
            self.assertEqual(again["personal_revision"], 2)
        finally:
            session.close()


class PromptContractTests(PromptCase):
    def _publish_contract_2_drop_difficult(self):
        self.sync(
            [
                make_bundle(
                    "daily_other_activities",
                    2,
                    1,
                    drop_fields=("afternoon_outdoor",),
                )
            ]
        )

    def test_required_upgrade_keeps_text_and_orphans_removed_field(self):
        self._publish_contract_2_drop_difficult()
        out = self.prompt("daily_other_activities")
        self.assertTrue(out["adaptation_required"])
        self.assertEqual(out["required_contract_version"], 2)
        self.assertEqual(out["contract_version"], 1)
        # Removed field is queryable as orphaned with the current text.
        self.assertIn(
            "afternoon_outdoor",
            out["orphaned_guidance"],
        )

    def test_normal_edit_stays_old_contract_and_adapt_clears(self):
        self._publish_contract_2_drop_difficult()
        old_guidance = dict(_task_bundle("daily_other_activities")["guidance_defaults_json"])
        old_guidance["morning_talk"] = "旧契约修改"
        edited = self.edit(
            "daily_other_activities", old_guidance, expected=1, contract=1
        )
        self.assertTrue(edited["adaptation_required"])
        self.assertEqual(edited["contract_version"], 1)
        self.assertEqual(edited["guidance"]["morning_talk"], "旧契约修改")

        # A normal edit that pretends to be the required contract is refused.
        with self.assertRaises(LocalError) as ctx:
            self.edit(
                "daily_other_activities", old_guidance, expected=2, contract=2
            )
        self.assertEqual(ctx.exception.code, "PROMPT_ADAPTATION_REQUIRED")

        # Explicit adapt to the current required contract.
        session = self.session()
        try:
            bundle = prompt_bundles._normalize_manifest(
                [
                    make_bundle(
                        "daily_other_activities", 2, 1, drop_fields=("afternoon_outdoor",)
                    )
                ]
            )[(("daily_other_activities"), 2, 1)]
            new_guidance = dict(bundle["guidance_defaults_json"])
            adapted = prompt_service.adapt_prompt(
                session,
                task_type="daily_other_activities",
                expected_personal_revision=2,
                target_contract_version=2,
                target_default_revision=1,
                guidance=new_guidance,
                request_id=str(uuid.uuid4()),
            )
        finally:
            session.close()
        self.assertFalse(adapted["adaptation_required"])
        self.assertEqual(adapted["contract_version"], 2)
        self.assertEqual(adapted["guidance"]["morning_talk"], new_guidance["morning_talk"])
        self.assertIn("afternoon_outdoor", adapted["orphaned_guidance"])

    def test_adapt_target_must_be_current_required(self):
        session = self.session()
        try:
            with self.assertRaises(LocalError) as ctx:
                prompt_service.adapt_prompt(
                    session,
                    task_type="daily_other_activities",
                    expected_personal_revision=1,
                    target_contract_version=2,
                    target_default_revision=1,
                    guidance={},
                    request_id=str(uuid.uuid4()),
                )
            self.assertEqual(ctx.exception.code, "PROMPT_CONTRACT_CHANGED")
        finally:
            session.close()

    def test_repeated_contract_evolution_keeps_latest_orphan_text(self):
        # c1 -> edit theme T1
        guidance = dict(_task_bundle("daily_other_activities")["guidance_defaults_json"])
        guidance["morning_talk"] = "T1"
        self.edit("daily_other_activities", guidance, expected=1, contract=1)
        # c2 removes theme -> orphaned T1
        self.sync(
            [
                make_bundle(
                    "daily_other_activities", 2, 1, drop_fields=("morning_talk",)
                )
            ]
        )
        out = self.prompt("daily_other_activities")
        self.assertEqual(out["orphaned_guidance"]["morning_talk"], "T1")
        # adapt to c2
        c2 = prompt_bundles._normalize_manifest(
            [make_bundle("daily_other_activities", 2, 1, drop_fields=("morning_talk",))]
        )["daily_other_activities", 2, 1]
        session = self.session()
        try:
            prompt_service.adapt_prompt(
                session,
                task_type="daily_other_activities",
                expected_personal_revision=2,
                target_contract_version=2,
                target_default_revision=1,
                guidance=dict(c2["guidance_defaults_json"]),
                request_id=str(uuid.uuid4()),
            )
        finally:
            session.close()
        # c3 re-adds theme (same six fields) -> adapt back
        self.sync([make_bundle("daily_other_activities", 3, 1)])
        session = self.session()
        try:
            prompt_service.adapt_prompt(
                session,
                task_type="daily_other_activities",
                expected_personal_revision=3,
                target_contract_version=3,
                target_default_revision=1,
                guidance=dict(_task_bundle("daily_other_activities")["guidance_defaults_json"]),
                request_id=str(uuid.uuid4()),
            )
        finally:
            session.close()
        # edit theme to the latest teacher text T2
        latest = dict(_task_bundle("daily_other_activities")["guidance_defaults_json"])
        latest["morning_talk"] = "T2"
        self.edit("daily_other_activities", latest, expected=4, contract=3)
        # c4 removes theme again -> orphaned must be T2, not the stale T1
        self.sync([make_bundle("daily_other_activities", 4, 1, drop_fields=("morning_talk",))])
        out = self.prompt("daily_other_activities")
        self.assertEqual(out["orphaned_guidance"]["morning_talk"], "T2")

    def test_same_contract_shape_change_is_refused(self):
        with self.assertRaises(LocalError) as ctx:
            self.sync(
                [
                    make_bundle(
                        "daily_other_activities", 1, 4, drop_fields=("morning_talk",)
                    )
                ]
            )
        self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")

    def test_same_key_different_hash_conflict_leaves_state(self):
        bad = make_bundle(
            "daily_other_activities", 1, 1, text={"morning_talk": "different"}
        )
        with self.assertRaises(LocalError) as ctx:
            self.sync([bad])
        self.assertEqual(ctx.exception.code, "PROMPT_BUNDLE_CONFLICT")
        # The seeded bundle and the personal head are unchanged.
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT bundle_hash FROM local_prompt_bundles "
                "WHERE task_type='daily_other_activities' AND contract_version=1 "
                "AND default_revision=1",
            ),
            _bundle_at("daily_other_activities", 1, 1)["bundle_hash"],
        )
        self.assertEqual(self.revision_of("daily_other_activities"), 1)


class PromptReceiptTests(PromptCase):
    def _valid_guidance(self):
        return dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"])

    def test_success_receipt_priority_over_stale_expected(self):
        rid = str(uuid.uuid4())
        guidance = self._valid_guidance()
        guidance["theme"] = "receipt"
        first = self.edit(
            "daily_lesson_split", guidance, expected=1, contract=2, request_id=rid
        )
        self.assertEqual(first["personal_revision"], 2)
        # Same request id again with a now-stale expected revision replays.
        replay = self.edit(
            "daily_lesson_split", guidance, expected=1, contract=2, request_id=rid
        )
        self.assertEqual(replay["personal_revision"], 2)
        # The receipt is globally readable.
        status, body = self.http_client().get(f"/api/local/ai/operations/{rid}")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["operation_kind"], "ai_prompt_edit")

    def test_different_body_same_request_id_conflict(self):
        rid = str(uuid.uuid4())
        guidance = self._valid_guidance()
        guidance["theme"] = "one"
        self.edit(
            "daily_lesson_split", guidance, expected=1, contract=2, request_id=rid
        )
        other = self._valid_guidance()
        other["theme"] = "two"
        with self.assertRaises(LocalError) as ctx:
            self.edit(
                "daily_lesson_split", other, expected=2, contract=2, request_id=rid
            )
        self.assertEqual(ctx.exception.code, "AI_REQUEST_CONFLICT")

    def test_cross_domain_same_request_id_conflict(self):
        # An AI-config receipt exists for the id; a prompt op must 409.
        rid = str(uuid.uuid4())
        from app.local import ai_config_service

        session = self.session()
        try:
            ai_config_service.patch_config(
                session,
                expected_ai_config_version=0,
                base_url="https://api.example.com/v1",
                model="m",
                secret=None,
                secret_provided=False,
                request_id=rid,
                credential_root=self.credential_root,
            )
        finally:
            session.close()
        with self.assertRaises(LocalError) as ctx:
            self.edit(
                "daily_lesson_split", self._valid_guidance(), expected=1, contract=2,
                request_id=rid,
            )
        self.assertEqual(ctx.exception.code, "AI_REQUEST_CONFLICT")

    def test_commit_failure_rolls_back_without_half_version(self):
        guidance = self._valid_guidance()
        guidance["theme"] = "should not commit"
        before_versions = query_scalar(
            self.db,
            "SELECT count(*) FROM local_personal_prompt_versions "
            "WHERE task_type='daily_lesson_split'",
        )
        with mock.patch.object(
            prompt_service, "_store_receipt", side_effect=LocalStorageError()
        ):
            with self.assertRaises(LocalStorageError):
                self.edit(
                    "daily_lesson_split", guidance, expected=1, contract=2
                )
        self.assertEqual(self.revision_of("daily_lesson_split"), 1)
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT count(*) FROM local_personal_prompt_versions "
                "WHERE task_type='daily_lesson_split'",
            ),
            before_versions,
        )


class PromptHttpTests(PromptCase):
    def setUp(self) -> None:
        super().setUp()
        self.client = self.start_server(self.runtime).client()

    def test_session_host_origin_and_no_store(self):
        status, body = self.client.get("/api/local/ai/prompts", token=None)
        self.assertEqual(status, 401, body)
        status, body = self.client.get("/api/local/ai/prompts", host="evil.example")
        self.assertEqual(status, 403, body)
        status, body = self.client.patch(
            "/api/local/ai/prompts/daily_lesson_split",
            {
                "request_id": str(uuid.uuid4()),
                "expected_personal_revision": 1,
                "contract_version": 1,
                "guidance": dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"]),
            },
            origin="http://evil.example",
        )
        self.assertEqual(status, 403, body)
        status, body = self.client.get("/api/local/ai/prompts")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["items"][0]["task_type"], "daily_lesson_split")

    def test_scope_all_query_is_compatible_and_default_stays_daily(self):
        status, body = self.client.get("/api/local/ai/prompts")
        self.assertEqual(status, 200, body)
        self.assertEqual([item["task_type"] for item in body["items"]], list(TASKS))
        status, body = self.client.get("/api/local/ai/prompts?scope=all")
        self.assertEqual(status, 200, body)
        self.assertEqual(
            [item["task_type"] for item in body["items"]],
            list(REGISTERED_TASK_TYPES),
        )
        status, _body = self.client.get("/api/local/ai/prompts?scope=invalid")
        self.assertEqual(status, 422)

    def test_extra_field_and_strict_int_rejected_over_http(self):
        status, body = self.client.patch(
            "/api/local/ai/prompts/daily_lesson_split",
            {
                "request_id": str(uuid.uuid4()),
                "expected_personal_revision": 1,
                "contract_version": 1,
                "guidance": dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"]),
                "class_id": "x",
            },
        )
        self.assertEqual(status, 422, body)
        status, body = self.client.patch(
            "/api/local/ai/prompts/daily_lesson_split",
            {
                "request_id": str(uuid.uuid4()),
                "expected_personal_revision": True,
                "contract_version": 1,
                "guidance": dict(_task_bundle("daily_lesson_split")["guidance_defaults_json"]),
            },
        )
        self.assertEqual(status, 422, body)

    def test_sync_failure_blocks_ai_only(self):
        self.runtime.prompt_sync_error = "PROMPT_BUNDLE_CONFLICT"
        status, body = self.client.get("/api/local/ai/prompts")
        self.assertEqual(status, 503, body)
        # Manual read stays available.
        status, body = self.client.get("/api/local/context")
        self.assertEqual(status, 200, body)
        from tests.local.support import initialize_body

        status, body = self.client.post(
            "/api/daily-plans",
            {"plan_date": "2026-09-02"},
        )
        self.assertEqual(status, 201, body)


class FreshArchiveSyncTests(LocalTestCase):
    """R04: a refused package sync must not block fresh-archive initialization."""

    def _conflict_manifest(self):
        conflict = make_bundle(
            "daily_lesson_split", 1, 1, text={"process": "与登记包冲突的文字"}
        )
        r2 = make_bundle("daily_lesson_split", 1, 2, text={"theme": "r2 主题"})
        return (conflict, r2)

    def test_bad_pack_fresh_init_uses_registered_bundle_and_degrades_ai(self):
        with mock.patch.object(
            prompt_bundles, "PROMPT_BUNDLE_MANIFEST", self._conflict_manifest()
        ):
            runtime = self.make_runtime()
        self.assertEqual(runtime.prompt_sync_error, "PROMPT_BUNDLE_CONFLICT")
        client = self.start_server(runtime).client()
        status, body = client.post("/api/local/initialize", initialize_body())
        self.assertEqual(status, 201, body)
        # The first personal version references a *registered* bundle (frozen r1).
        row = query_rows(
            runtime.db_path,
            "SELECT contract_version, based_default_revision "
            "FROM local_personal_prompt_versions WHERE task_type='daily_lesson_split'",
        )[0]
        self.assertEqual(row["contract_version"], 1)
        self.assertEqual(row["based_default_revision"], 1)
        registered = query_scalar(
            runtime.db_path,
            "SELECT count(*) FROM local_prompt_bundles WHERE task_type='daily_lesson_split' "
            "AND contract_version=1 AND default_revision=1",
        )
        self.assertEqual(registered, 1)
        # Only AI prompts are blocked; manual paths stay usable.
        status, body = client.get("/api/local/ai/prompts")
        self.assertEqual(status, 503, body)
        status, body = client.get("/api/local/context")
        self.assertEqual(status, 200, body)
        status, body = client.post("/api/daily-plans", {"plan_date": "2026-09-02"})
        self.assertEqual(status, 201, body)

    def test_healthy_new_pack_uses_latest_registered_default_and_restart_keeps_revision(self):
        healthy = tuple(PROMPT_BUNDLE_MANIFEST)
        with mock.patch.object(prompt_bundles, "PROMPT_BUNDLE_MANIFEST", healthy):
            runtime = self.make_runtime()
            self.assertIsNone(runtime.prompt_sync_error)
            server = self.start_server(runtime)
            client = server.client()
            status, body = client.post("/api/local/initialize", initialize_body())
            self.assertEqual(status, 201, body)
            status, prompt = client.get("/api/local/ai/prompts/daily_lesson_split")
            self.assertEqual(status, 200, prompt)
            self.assertEqual(prompt["based_default_revision"], 1)
            self.assertEqual(prompt["latest_default_revision"], 1)
            self.assertEqual(
                prompt["guidance"]["theme"],
                _task_bundle("daily_lesson_split")["guidance_defaults_json"]["theme"],
            )
            before = prompt["personal_revision"]
            # Restart on the same data root (still the healthy package).
            server.stop()
            runtime.dispose()
            runtime2 = LocalRuntime(
                data_dir=runtime.data_dir, credential_root=self.credential_root
            )
            runtime2.prepare()
            self.addCleanup(runtime2.dispose)
            self.assertIsNone(runtime2.prompt_sync_error)
            session = runtime2.session()
            try:
                after = prompt_service.get_prompt(
                    session, task_type="daily_lesson_split"
                )
            finally:
                session.close()
            self.assertEqual(after["personal_revision"], before)


class InstalledSignedAdaptPackageUpgradeTests(LocalTestCase):
    """An installed signed contract-2 adapt package must survive the v3 build."""

    def test_signed_contract2_package_does_not_block_contract3_upgrade(self):
        data_dir = self.tmp_root / "installed-signed-adapt"
        signed = tuple(
            b
            for b in PROMPT_BUNDLE_MANIFEST
            if not (
                b["task_type"] == "daily_process_adapt"
                and b["contract_version"] == 3
            )
        ) + (
            make_bundle(
                "daily_process_adapt",
                2,
                2,
                text={
                    "process": (
                        "已安装签名适龄指导：先判断是否适合；无需调整时返回 "
                        "no_change。"
                    )
                },
            ),
        )
        with mock.patch.object(prompt_bundles, "PROMPT_BUNDLE_MANIFEST", signed):
            runtime = self.make_runtime(data_dir=data_dir)
            self.assertIsNone(runtime.prompt_sync_error)
            session = runtime.session()
            try:
                from app.local import profile_service
                from app.local.normalize import normalize_initialization

                profile_service.initialize(
                    session, normalize_initialization(**initialize_body())
                )
                bundle = session.get(
                    LocalPromptBundle, ("daily_process_adapt", 2, 2)
                )
                self.assertIsNotNone(bundle)
                old_hash = bundle.bundle_hash
            finally:
                session.close()
            runtime.dispose()

        runtime2 = LocalRuntime(
            data_dir=data_dir, credential_root=self.credential_root
        )
        self.addCleanup(runtime2.dispose)
        runtime2.prepare()
        self.assertIsNone(runtime2.prompt_sync_error)
        session = runtime2.session()
        try:
            head = session.get(
                LocalPersonalPromptHead,
                (
                    query_scalar(
                        runtime2.db_path, "SELECT id FROM local_profile"
                    ),
                    "daily_process_adapt",
                ),
            )
            self.assertIsNotNone(head)
            self.assertEqual(head.required_contract_version, 3)
            signed_bundle = session.get(
                LocalPromptBundle, ("daily_process_adapt", 2, 2)
            )
            self.assertIsNotNone(signed_bundle)
            self.assertEqual(signed_bundle.bundle_hash, old_hash)
            self.assertEqual(
                ai_task_service._adapt_source_revision_expected(
                    session, "daily_process_adapt"
                ),
                5,
            )
            prompt = prompt_service.get_prompt(
                session, task_type="daily_process_adapt"
            )
            self.assertEqual(prompt["contract_version"], 3)
            self.assertEqual(prompt["based_default_revision"], 1)
            self.assertIn("不得返回 no_change", prompt["guidance"]["process"])
            new_bundle = session.get(
                LocalPromptBundle, ("daily_process_adapt", 3, 1)
            )
            self.assertIsNotNone(new_bundle)
            wire = json.loads(
                ai_task_service._render_system_text(
                    "daily_process_adapt",
                    3,
                    new_bundle.output_schema_json,
                    prompt["guidance"],
                    adapt_source=5,
                )
            )
            self.assertEqual(
                wire["output_contract"]["properties"]["operation"]["enum"],
                ["replace", "insert"],
            )
            instructions = "\n".join(wire["instructions"])
            self.assertIn("不得返回 no_change", instructions)
            self.assertNotIn("无需调整返回 no_change", instructions)
            self.assertEqual(
                wire["guidance"]["process"], prompt["guidance"]["process"]
            )
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()