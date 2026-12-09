"""2026-12-09 daily split review and six-column adapt (synthetic only).

No real lesson body, teacher material, account, key or model reply is used.
The split flow goes through the real task -> candidate -> preview -> adopt path
so the test proves the actual task entry does not backfill source templates and
does not reject model differences.  The adapt flow proves the top-level stage
patch, operation metadata, renumbering and old-candidate compatibility.
"""

from __future__ import annotations

import hashlib
import json
import unittest
import uuid
from datetime import date

from app.daily_process_contract import (
    DailyProcessContractError,
    expand_adapt_stage_patch,
)
from app.local import (
    ai_adoption,
    ai_candidates,
    ai_config_service,
    ai_task_service,
    daily_plan_service,
    profile_service,
)
from app.local.ai_provenance import BASELINE_KEY
from app.local.base import utc_now
from app.local.models import LocalAICandidate
from app.local.normalize import normalize_initialization
from app.local.prompt_bundles import canonical_json, initial_prompt_seed
from tests.local.support import LocalTestCase, initialize_body, query_scalar

RAW_LESSON = """拾叶
中班 科学

活动目标
1．能观察叶片的颜色和形状。
2．愿意和同伴交流发现。

活动准备
1．各种树叶若干。
2．放大镜6个。

活动过程
一、观察
——教师：你发现了什么？
——幼儿：叶子是绿色的。
二、比较
——教师：这两片叶子哪里一样？
——幼兒：它们都是长长的。
"""

SPLIT_REVIEW = {
    "group_activity": {
        # Deliberate obvious typo correction, changed quantity, omitted last
        # stage and inferred key/difficult points: all legal review material.
        "theme": "拾叶",
        "objectives": "1. 能观察叶片的颜色和形状。\n2. 愿意和同伴交流发现。",
        "preparation": "1. 各种树叶若干。\n2. 放大镜8个。",
        "key_points": "观察叶片的颜色和形状。",
        "difficult_points": "用语言表达自己的发现。",
        "process": "一、观察\n师：你发现了什么？\n幼：叶子是绿色的。",
    }
}

SAVED_PROCESS = (
    "一、观察\n"
    "师：看看树叶。\n"
    "二、观察\n"
    "师：再摸一摸树叶。\n"
    "三、整理\n"
    "师：把树叶放回原处。"
)


class Dec09PromptWireTests(unittest.TestCase):
    def test_new_default_prompts_are_seeded(self):
        seed = initial_prompt_seed()
        split = seed["daily_lesson_split"]
        adapt = seed["daily_process_adapt"]
        self.assertEqual(split["contract_version"], 2)
        self.assertEqual(split["default_revision"], 1)
        self.assertEqual(adapt["contract_version"], 2)
        self.assertEqual(adapt["default_revision"], 1)
        joined_split = "\n".join(split["guidance"].values())
        self.assertIn("先纠正上下文能确定的明显错别字", joined_split)
        self.assertIn("依据本课活动和目标归纳一点", joined_split)
        self.assertIn("一、", joined_split)
        self.assertIn('"operation":"no_change"', adapt["guidance"]["process"])
        self.assertIn("after_step_index", adapt["guidance"]["process"])

    def test_rendered_system_prompts_match_the_product_rules(self):
        split = json.loads(
            ai_task_service._render_system_text("daily_lesson_split", 2, {}, {})
        )
        adapt = json.loads(
            ai_task_service._render_system_text("daily_process_adapt", 2, {}, {})
        )
        split_text = "\n".join(split["instructions"])
        adapt_text = "\n".join(adapt["instructions"])
        self.assertIn("先纠正上下文能确定的明显错别字", split_text)
        self.assertIn("可能遗漏或无法逐段对应都不构成拆分失败", split_text)
        self.assertIn("不要按教材模板回填", split_text)
        self.assertIn('"operation":"no_change"', adapt_text)
        self.assertIn("after_step_index:0", adapt_text)
        self.assertIn("只因插入而顺延的编号由本机处理", adapt_text)
        self.assertIn("按环节索引定位", adapt_text)

    def test_wire_adapt_uses_six_columns_and_top_level_indices(self):
        payload = {
            "process_source": SAVED_PROCESS,
            "grade": "middle",
            "activity": {
                "theme": "拾叶",
                "objectives": "观察树叶",
                "preparation": "树叶若干",
                "key_points": "观察",
                "difficult_points": "表达",
                "process": SAVED_PROCESS,
            },
        }
        wire = ai_task_service.adapt_wire_payload(payload)
        self.assertEqual(
            [step["index"] for step in wire["adapt_steps"]], [1, 2, 3]
        )
        self.assertEqual(wire["adapt_steps"][1]["title"], "观察")
        self.assertEqual(wire["activity"]["theme"], "拾叶")
        # The persisted payload is not mutated by the wire-only enrichment.
        self.assertNotIn("adapt_steps", payload)

    def test_invalid_new_patch_shapes_fail_locally_without_index_errors(self):
        for patch in (
            {"operation": "replace", "step_index": 99, "text": "无效"},
            {"operation": "replace", "step_index": True, "text": "无效"},
            {"operation": "insert", "after_step_index": 22, "text": "无效"},
            {"operation": "insert", "after_step_index": False, "text": "无效"},
            {"operation": "replace", "step_index": 1},
            {"operation": "replace", "step_index": 1, "text": 1},
        ):
            with self.subTest(patch=patch):
                with self.assertRaises(DailyProcessContractError):
                    expand_adapt_stage_patch(patch, SAVED_PROCESS)

    def test_wire_without_activity_keeps_historical_step_index(self):
        payload = {
            "process_source": "1. 导入\n师：看看。\n2. 观察",
            "grade": "middle",
        }
        wire = ai_task_service.adapt_wire_payload(payload)
        self.assertEqual(
            [step["index"] for step in wire["adapt_steps"]], [1, 2]
        )


class Dec09Case(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = self.make_runtime()
        self.db = self.runtime.db_path
        self.session = self.runtime.session()
        self.addCleanup(self.session.close)
        profile_service.initialize(
            self.session, normalize_initialization(**initialize_body())
        )
        self.session.commit()
        ai_adoption.reset_tokens()
        self.configure_ai()
        self.plan = daily_plan_service.create_or_open(
            self.session,
            plan_date=date(2026, 9, 2),
            raw_lesson_plan=RAW_LESSON,
            adopted_content={},
        )[0]

    def configure_ai(self, *, model="test-model", secret="s3cret") -> None:
        version = query_scalar(
            self.db, "SELECT current_config_version FROM local_ai_state"
        )
        ai_config_service.patch_config(
            self.session,
            expected_ai_config_version=version or 0,
            base_url="https://api.example.com/v1",
            model=model,
            secret=secret,
            secret_provided=True,
            request_id=str(uuid.uuid4()),
            credential_root=self.runtime.credential_root,
        )

    def content_version(self, plan_id: str) -> int:
        return int(
            query_scalar(
                self.db,
                "SELECT current_content_version FROM local_daily_plans WHERE id = ?",
                (plan_id,),
            )
        )

    def generate(self, task_type: str, candidate: dict, **kwargs) -> str:
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type=task_type,
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
            **kwargs,
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim, result)
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(self.session, claim, utc_now())
        )
        ok = ai_task_service.finalize_success(
            self.session,
            claim,
            {
                "kind": "success",
                "candidate_text": json.dumps(candidate, ensure_ascii=False),
            },
            utc_now(),
        )
        self.assertTrue(ok)
        candidate_id = query_scalar(
            self.db,
            "SELECT id FROM local_ai_candidates WHERE execution_id = ?",
            (claim.execution_id,),
        )
        self.assertIsNotNone(candidate_id)
        return candidate_id

    def detail(self, candidate_id: str) -> dict:
        self.session.expire_all()
        return ai_candidates.get_candidate(
            self.session, plan_id=self.plan["id"], candidate_id=candidate_id
        )

    def preview(self, candidate_id: str, selected: list[str], edited: dict) -> dict:
        self.session.expire_all()
        return ai_adoption.preview_adoption(
            self.session,
            plan_id=self.plan["id"],
            candidate_id=candidate_id,
            expected_content_version=self.content_version(self.plan["id"]),
            selected_targets=selected,
            edited_candidate=edited,
        )

    def adopt(self, candidate_id: str, token: str) -> dict:
        self.session.expire_all()
        return ai_adoption.adopt(
            self.session,
            plan_id=self.plan["id"],
            candidate_id=candidate_id,
            expected_content_version=self.content_version(self.plan["id"]),
            preview_token=token,
            request_id=str(uuid.uuid4()),
        )

    def plan_content(self) -> dict:
        self.session.expire_all()
        return daily_plan_service.get_plan(
            self.session, plan_id=self.plan["id"]
        )["content"]


class SplitReviewFlowTests(Dec09Case):
    def test_split_review_keeps_model_result_and_raw_plan(self):
        candidate_id = self.generate("daily_lesson_split", SPLIT_REVIEW)
        detail = self.detail(candidate_id)
        self.assertEqual(detail["raw_candidate"], SPLIT_REVIEW)
        self.assertEqual(
            detail["source"]["source_excerpt"]["raw_lesson_plan"], RAW_LESSON
        )
        preview = self.preview(
            candidate_id, ["group_activity"], SPLIT_REVIEW
        )
        self.adopt(candidate_id, preview["preview_token"])
        content = self.plan_content()
        self.assertEqual(content["raw_lesson_plan"], RAW_LESSON)
        self.assertEqual(
            content["adopted_content"]["group_activity"],
            SPLIT_REVIEW["group_activity"],
        )
        # Baseline is the generated model process, never the raw excerpt.
        self.assertEqual(
            content["split_baseline"][BASELINE_KEY],
            SPLIT_REVIEW["group_activity"]["process"],
        )
        self.assertEqual(self.detail(candidate_id)["raw_candidate"], SPLIT_REVIEW)

    def test_structural_error_is_still_classified(self):
        task, _ = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_lesson_split",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(self.session, claim, utc_now())
        )
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(
                        {"group_activity": {"theme": 1}}
                    ),
                },
                utc_now(),
            )
        )
        row = query_scalar(
            self.db,
            "SELECT reason FROM local_ai_tasks WHERE id = ?",
            (task["id"],),
        )
        self.assertEqual(row, "candidate_contract_invalid")
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT count(*) FROM local_ai_candidates WHERE task_id = ?",
                (task["id"],),
            ),
            0,
        )


class AdaptStageFlowTests(Dec09Case):
    def setUp(self):
        super().setUp()
        split_id = self.generate("daily_lesson_split", SPLIT_REVIEW)
        split_edit = json.loads(json.dumps(SPLIT_REVIEW))
        split_edit["group_activity"]["process"] = SAVED_PROCESS
        preview = self.preview(split_id, ["group_activity"], split_edit)
        self.adopt(split_id, preview["preview_token"])
        self.assertEqual(self.plan_content()["version"], 2)

    def test_replace_second_duplicate_stage_has_metadata_and_final_text(self):
        candidate_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用放大镜看看叶脉。",
            },
        )
        detail = self.detail(candidate_id)
        self.assertEqual(
            detail["raw_candidate"]["process_change"],
            {"operation": "replace", "step_index": 2},
        )
        process = detail["raw_candidate"]["group_activity"]["process"]
        self.assertIn("一、观察\n师：看看树叶。", process)
        self.assertIn("二、观察\n师：请用放大镜看看叶脉。", process)
        self.assertIn("三、整理", process)
        self.assertEqual(
            process.count("二、观察"), 1, "the same text is distinguished by index"
        )
        # The adoption edit contract keeps the historical {process} shape.
        preview = self.preview(
            candidate_id, ["group_activity.process"], {"process": process}
        )
        self.adopt(candidate_id, preview["preview_token"])
        self.assertEqual(
            self.plan_content()["adopted_content"]["group_activity"]["process"],
            process,
        )

    def test_no_change_keeps_the_whole_process(self):
        candidate_id = self.generate(
            "daily_process_adapt", {"operation": "no_change"}
        )
        detail = self.detail(candidate_id)
        self.assertEqual(
            detail["raw_candidate"],
            {
                "process_change": {"operation": "no_change"},
                "group_activity": {"process": SAVED_PROCESS},
            },
        )
        preview = self.preview(
            candidate_id, ["group_activity.process"], {"process": SAVED_PROCESS}
        )
        result = self.adopt(candidate_id, preview["preview_token"])
        self.assertFalse(result["changed"])
        self.assertEqual(
            self.plan_content()["adopted_content"]["group_activity"]["process"],
            SAVED_PROCESS,
        )

    def test_replace_with_the_same_second_stage_is_no_change(self):
        candidate_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：再摸一摸树叶。",
            },
        )
        detail = self.detail(candidate_id)
        self.assertEqual(
            detail["raw_candidate"],
            {
                "process_change": {"operation": "no_change"},
                "group_activity": {"process": SAVED_PROCESS},
            },
        )
        preview = self.preview(
            candidate_id, ["group_activity.process"], {"process": SAVED_PROCESS}
        )
        result = self.adopt(candidate_id, preview["preview_token"])
        self.assertFalse(result["changed"])

    def test_insert_at_front_and_middle_renumbers_later_stages(self):
        front_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "insert",
                "after_step_index": 0,
                "text": "准备\n师：每人拿一片树叶。",
            },
        )
        front = self.detail(front_id)["raw_candidate"]
        self.assertEqual(
            front["process_change"],
            {"operation": "insert", "after_step_index": 0},
        )
        front_process = front["group_activity"]["process"]
        self.assertTrue(front_process.startswith("一、准备\n师：每人拿一片树叶。"))
        self.assertIn("二、观察\n师：看看树叶。", front_process)
        self.assertIn("三、观察\n师：再摸一摸树叶。", front_process)
        self.assertIn("四、整理", front_process)

        # Persist the front insert before generating the middle one.
        preview = self.preview(
            front_id, ["group_activity.process"], {"process": front_process}
        )
        self.adopt(front_id, preview["preview_token"])

        middle_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "insert",
                "after_step_index": 1,
                "text": "触摸\n师：摸一摸叶子的正面和背面。",
            },
        )
        middle = self.detail(middle_id)["raw_candidate"]
        self.assertEqual(
            middle["process_change"],
            {"operation": "insert", "after_step_index": 1},
        )
        middle_process = middle["group_activity"]["process"]
        self.assertIn(
            "一、准备\n师：每人拿一片树叶。\n二、触摸\n师：摸一摸叶子的正面和背面。\n三、观察\n师：看看树叶。",
            middle_process,
        )
        self.assertIn("五、整理", middle_process)

    def test_new_task_rejects_a_full_process_reply(self):
        task, _ = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(self.session, claim, utc_now())
        )
        # A new task must use one of the three operations; the full-process
        # shape is only for historical tasks/candidates.  The failure handler
        # returns true for a handled failure; the task itself must not succeed.
        ai_task_service.finalize_success(
            self.session,
            claim,
            {
                "kind": "success",
                "candidate_text": json.dumps(
                    {"process": SAVED_PROCESS}, ensure_ascii=False
                ),
            },
            utc_now(),
        )
        status, reason = self.session.execute(
            __import__("sqlalchemy").text(
                "SELECT status, reason FROM local_ai_tasks WHERE id = :id"
            ),
            {"id": task["id"]},
        ).one()
        self.assertIn(status, ("retry_wait", "failed"))
        self.assertEqual(reason, "output_invalid")
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT count(*) FROM local_ai_candidates WHERE task_id = ?",
                (task["id"],),
            ),
            0,
        )

    def test_historical_saved_full_process_candidate_still_reads_and_adopts(self):
        # Build a normal new candidate first, then replace its persisted body
        # with the historical {process} shape to prove saved-candidate reads,
        # previews and adoption remain compatible.
        candidate_id = self.generate(
            "daily_process_adapt", {"operation": "no_change"}
        )
        old_candidate = {"process": SAVED_PROCESS + "\n师：谢谢树叶。"}
        self.session.expire_all()
        candidate = self.session.get(LocalAICandidate, candidate_id)
        self.assertIsNotNone(candidate)
        candidate.raw_candidate_json = old_candidate
        candidate.candidate_hash = hashlib.sha256(
            canonical_json(old_candidate).encode("utf-8")
        ).hexdigest()
        self.session.commit()
        detail = self.detail(candidate_id)
        self.assertEqual(detail["raw_candidate"], old_candidate)
        preview = self.preview(
            candidate_id, ["group_activity.process"], old_candidate
        )
        self.adopt(candidate_id, preview["preview_token"])
        self.assertEqual(
            self.plan_content()["adopted_content"]["group_activity"]["process"],
            old_candidate["process"],
        )

    def test_invalid_index_is_a_definite_structural_failure(self):
        task, _ = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(self.session, claim, utc_now())
        )
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(
                        {
                            "operation": "replace",
                            "step_index": 99,
                            "text": "不存在\n师：没有这个环节。",
                        },
                        ensure_ascii=False,
                    ),
                },
                utc_now(),
            )
        )
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT reason FROM local_ai_tasks WHERE id = ?",
                (task["id"],),
            ),
            "output_invalid",
        )
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT count(*) FROM local_ai_candidates WHERE task_id = ?",
                (task["id"],),
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main()
