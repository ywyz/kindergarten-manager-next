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
    source_stage_outline,
    split_classroom_scope,
)
from app.local import (
    ai_adoption,
    ai_candidates,
    ai_config_service,
    ai_inputs,
    ai_task_service,
    daily_plan_service,
    profile_service,
)
from app.local.ai_provenance import BASELINE_KEY
from app.local.base import utc_now
from app.local.errors import (
    LocalAiSourceChanged,
    LocalAiTargetChanged,
    LocalValidationError,
)
from app.local.models import LocalAICandidate, LocalAIInput
from app.local.normalize import normalize_initialization
from app.local.prompt_bundles import (
    PROMPT_BUNDLE_MANIFEST,
    canonical_json,
    initial_prompt_seed,
)
from app.local.tx import begin_immediate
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
        self.assertEqual(adapt["contract_version"], 3)
        self.assertEqual(adapt["default_revision"], 1)
        joined_split = "\n".join(split["guidance"].values())
        self.assertIn("先纠正上下文能确定的明显错别字", joined_split)
        self.assertIn("依据本课活动和目标归纳一点", joined_split)
        self.assertIn("一、", joined_split)
        self.assertNotIn('"operation":"no_change"', adapt["guidance"]["process"])
        self.assertIn("不得返回 no_change", adapt["guidance"]["process"])
        self.assertIn("实质修改一个一级教学环节", adapt["guidance"]["process"])
        self.assertIn("after_step_index", adapt["guidance"]["process"])
        bounded = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=7
            )
        )
        bounded_text = "\n".join(bounded["instructions"])
        self.assertIn("正文的最后一个实际教学步骤", bounded_text)
        self.assertIn("课后建议", bounded_text)
        self.assertIn("独立参考表", bounded_text)
        self.assertIn("正文内的动作说明", bounded_text)
        self.assertIn("环节内部或环节末尾的“提示”", bounded_text)
        self.assertIn("课堂操作限制", bounded_text)
        self.assertIn("不得因为其中出现课后、区域、家庭等字样", bounded_text)
        self.assertIn("教学变式", bounded_text)
        self.assertIn("温馨提示", bounded_text)
        self.assertIn("objectives 只整理原文活动目标栏", bounded_text)
        self.assertIn("分年龄或分班表格", bounded_text)
        self.assertIn("舞步表", bounded_text)
        self.assertIn("source_outline", bounded_text)
        self.assertIn("classroom_process_text", bounded_text)
        self.assertIn("游戏玩法说明", bounded_text)
        self.assertIn("保留原句、原栏目顺序", bounded_text)
        self.assertIn("不总结、不概括", bounded_text)
        self.assertIn("只在原文存在明确准备栏时忠实提取该栏", bounded_text)
        self.assertNotIn("正文明确引用的本班课堂器材", bounded_text)
        self.assertIn("不得改变教师口令中的动作关系", bounded_text)
        self.assertIn("动作原短句和动词之间的连词、重复标记必须逐字保留", bounded_text)
        self.assertIn("不得补写连词、助词或重复标记", bounded_text)
        self.assertIn("不得新增“边……边……”", bounded_text)
        self.assertNotIn("边走跑边看", bounded_text)
        self.assertNotIn("边走边跑边看", bounded_text)
        self.assertIn("“本教案来自……”", bounded_text)
        r6_boundary = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=6
            )
        )
        r6_text = "\n".join(r6_boundary["instructions"])
        self.assertIn("只在原文存在明确准备栏时忠实提取该栏", r6_text)
        self.assertNotIn("不得改变教师口令中的动作关系", r6_text)
        self.assertNotIn("动作原短句和动词之间的连词", r6_text)
        r4_boundary = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=4
            )
        )
        r4_text = "\n".join(r4_boundary["instructions"])
        self.assertIn("source_outline", r4_text)
        self.assertNotIn("classroom_process_text", r4_text)
        r5_boundary = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=5
            )
        )
        r5_text = "\n".join(r5_boundary["instructions"])
        self.assertIn("正文明确引用的本班课堂器材", r5_text)
        self.assertNotIn("只在原文存在明确准备栏时忠实提取该栏", r5_text)
        r3_boundary = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=3
            )
        )
        r3_text = "\n".join(r3_boundary["instructions"])
        self.assertIn("教学变式", r3_text)
        self.assertNotIn("source_outline", r3_text)
        r2_boundary = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=2
            )
        )
        self.assertNotIn("教学变式", "\n".join(r2_boundary["instructions"]))
        old_boundary = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=1
            )
        )
        old_boundary_text = "\n".join(old_boundary["instructions"])
        self.assertNotIn("课堂操作限制", old_boundary_text)
        v1_split = max(
            (
                bundle
                for bundle in PROMPT_BUNDLE_MANIFEST
                if bundle["task_type"] == "daily_lesson_split"
                and bundle["contract_version"] == 1
            ),
            key=lambda bundle: bundle["default_revision"],
        )
        old = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split",
                1,
                v1_split["output_schema_json"],
                v1_split["guidance_defaults_json"],
                split_boundary=True,
            )
        )
        self.assertNotIn(
            "正文的最后一个实际教学步骤",
            "\n".join(old["instructions"]),
        )

    def test_rendered_system_prompts_match_the_product_rules(self):
        split = json.loads(
            ai_task_service._render_system_text(
                "daily_lesson_split", 2, {}, {}, split_boundary=7
            )
        )
        adapt = json.loads(
            ai_task_service._render_system_text(
                "daily_process_adapt", 3, {}, {}, adapt_source=5
            )
        )
        old_adapt = json.loads(
            ai_task_service._render_system_text(
                "daily_process_adapt", 2, {}, {}, adapt_source=4
            )
        )
        split_text = "\n".join(split["instructions"])
        adapt_text = "\n".join(adapt["instructions"])
        old_adapt_text = "\n".join(old_adapt["instructions"])
        self.assertIn("先纠正上下文能确定的明显错别字", split_text)
        self.assertIn("可能遗漏或无法逐段对应都不构成拆分失败", split_text)
        self.assertIn("不要按教材模板回填", split_text)
        self.assertIn("不得返回 no_change", adapt_text)
        self.assertNotIn("无需调整返回 no_change", adapt_text)
        self.assertIn("必须且只能返回 replace 或 insert", adapt_text)
        self.assertIn("不得只改环节标题", adapt_text)
        self.assertIn("每一次/每一句/最后一次", adapt_text)
        self.assertIn("不得编造班级人数", adapt_text)
        self.assertIn("幼儿选择、决定或表达的主体", adapt_text)
        self.assertIn("节拍或动作切换点", adapt_text)
        self.assertIn("不得预支下一环节材料", adapt_text)
        self.assertIn("开放可操作指令", adapt_text)
        self.assertIn("可替换例子", adapt_text)
        self.assertIn("只按当前环节实际可用的材料核对", adapt_text)
        self.assertEqual(
            adapt["output_contract"]["properties"]["operation"]["enum"],
            ["replace", "insert"],
        )
        self.assertIn("after_step_index:0", adapt_text)
        self.assertIn("只因插入而顺延的编号由本机处理", adapt_text)
        self.assertIn("按环节索引定位", adapt_text)
        self.assertIn('"operation":"no_change"', old_adapt_text)
        self.assertIn("不得返回 no_change", old_adapt_text)
        sourced = json.loads(
            ai_task_service._render_system_text(
                "daily_process_adapt",
                2,
                {},
                {},
                adapt_source=4,
            )
        )
        sourced_text = "\n".join(sourced["instructions"])
        self.assertIn("不得新增或替换原文、准备和附录中", sourced_text)
        self.assertIn("未准备的材料或图片", sourced_text)
        self.assertIn("原有因果关系、动作方向、动作方法", sourced_text)
        self.assertIn("课堂创编、想象或假设性提问", sourced_text)
        self.assertIn("足够的课堂练习机会", sourced_text)
        self.assertIn("核心动作全部改成观看或讲解", sourced_text)
        self.assertIn("开放性问题、猜测和多种可能回答", sourced_text)
        self.assertIn("附操谱、歌曲、动作说明或图示", sourced_text)
        self.assertIn("指认、触摸、演示等操作必须有已准备或在场的对象", sourced_text)
        self.assertIn("核心动作类别", sourced_text)
        self.assertIn("慢速版、分解版、观察或讲解", sourced_text)
        self.assertIn("其余环节保持原样", sourced_text)
        self.assertIn("不得为了满足“必须新增”", sourced_text)
        r2_source = json.loads(
            ai_task_service._render_system_text(
                "daily_process_adapt",
                2,
                {},
                {},
                adapt_source=2,
            )
        )
        r2_text = "\n".join(r2_source["instructions"])
        self.assertNotIn("开放性问题、猜测和多种可能回答", r2_text)
        plain_adapt = json.loads(
            ai_task_service._render_system_text(
                "daily_process_adapt", 2, {}, {}
            )
        )
        self.assertNotIn(
            "不得新增或替换原文、准备和附录中",
            "\n".join(plain_adapt["instructions"]),
        )

    def test_word_top_bullets_form_a_conservative_outline(self):
        raw = (
            "活动目标\n1. 愿意倾听。\n\n活动准备\n1. 手偶一个。\n\n"
            "活动过程\n"
            "\uf06c一、倾听故事第一段\n\uf0d8看一看画面。\n"
            "——教师：故事里有谁？\n——幼儿：有小兔。\n"
            "\uf06c二、倾听故事第二段\n——教师：后来呢？\n"
            "\uf06c三、完整欣赏\n\uf0d8完整看一遍。\n"
            "\uf06c四、随音乐表演\n——教师：跟着音乐做动作。\n"
            "\uf06c五、自由创编\n\uf0d8创编一个动作。\n\n"
            "温馨提示\n1. 活动中注意安全。\n"
            "\uf06c资料一：附录里的资料\n\uf06c资料二：另一份资料\n"
            "\n附录\n动作参考表\n"
        )
        outline = source_stage_outline(raw)
        self.assertEqual(
            outline,
            [
                "一、倾听故事第一段",
                "二、倾听故事第二段",
                "三、完整欣赏",
                "四、随音乐表演",
                "五、自由创编",
            ],
        )
        self.assertNotIn("看一看画面", "".join(outline))
        self.assertNotIn("故事里有谁", "".join(outline))
        self.assertNotIn("温馨提示", "".join(outline))

    def test_outline_is_withheld_when_it_exceeds_the_input_capacity(self):
        raw = (
            "活动目标\n1. 愿意倾听。\n\n活动准备\n1. 手偶一个。\n\n"
            "活动过程\n"
            + "\n".join(
                f"\uf06c第{i}个活动\n——教师：看这里。"
                for i in range(1, 66)
            )
            + "\n温馨提示\n独立提示"
        )
        self.assertIsNone(source_stage_outline(raw))

    def test_classroom_scope_excludes_a_clear_post_lesson_tail(self):
        raw = (
            "活动过程\n"
            "\uf06c一、倾听故事第一段\n\uf0d8看画面。\n"
            "——教师：故事里有谁？\n"
            "\uf06c二、倾听故事第二段\n——教师：后来呢？\n"
            "\uf06c三、完整欣赏\n\uf0d8完整看一遍。\n"
            "\uf06c四、随音乐表演\n——教师：跟着音乐做动作。\n"
            "\uf06c五、自由创编\n\uf0d8创编一个动作。\n"
            "\n温馨提示\n教师建议与长颈鹿反馈。\n"
            "\uf06c附录资料\n不应进入正文。\n"
        )
        scope = split_classroom_scope(raw)
        self.assertIsNotNone(scope)
        classroom, post = scope
        self.assertTrue(classroom.rstrip().endswith("创编一个动作。"))
        self.assertNotIn("温馨提示", classroom)
        self.assertNotIn("附录资料", classroom)
        self.assertIn("温馨提示", post)

    def test_classroom_scope_keeps_an_inline_note_before_the_last_chinese_stage(self):
        raw = (
            "活动过程\n"
            "一、初步观察\n——请看图片。\n"
            "二、探索材料\n注意事项\n操作过后请收回材料。\n"
            "三、回顾与分享\n——你发现了什么？\n"
            "活动延伸\n回家说一说"
        )
        scope = split_classroom_scope(raw)
        self.assertIsNotNone(scope)
        classroom, post = scope
        self.assertIn("注意事项", classroom)
        self.assertIn("三、回顾与分享", classroom)
        self.assertNotIn("活动延伸", classroom)
        self.assertIn("活动延伸", post)

    def test_inline_tail_word_between_chinese_stages_keeps_the_last_stage(self):
        raw = (
            "活动过程\n"
            "一、初步观察\n——请看图片。\n"
            "二、探索材料\n注意事项\n操作过后请收回材料。\n"
            "三、回顾与分享\n——你发现了什么？\n"
            "活动延伸\n回家说一说"
        )
        self.assertEqual(
            source_stage_outline(raw),
            ["初步观察", "探索材料", "回顾与分享"],
        )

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

    def assert_generation_rejected(self, task_type: str, candidate: dict, **kwargs) -> str:
        task, _created = ai_task_service.create_task(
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
        self.assertIsNotNone(claim, task)
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(self.session, claim, utc_now())
        )
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(candidate, ensure_ascii=False),
                },
                utc_now(),
            )
        )
        begin_immediate(self.session)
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
        # This test helper deliberately runs several rejected attempts against
        # one synthetic plan.  Make each attempt terminal so the next one is not
        # blocked by the real single-live-task guard.
        self.session.execute(
            __import__("sqlalchemy").text(
                "UPDATE local_ai_tasks SET status = 'failed', reason = 'output_invalid' "
                "WHERE id = :id"
            ),
            {"id": task["id"]},
        )
        self.session.commit()
        return task["id"]

    def detail(self, candidate_id: str) -> dict:
        self.session.expire_all()
        return ai_candidates.get_candidate(
            self.session, plan_id=self.plan["id"], candidate_id=candidate_id
        )

    def preview(
        self, candidate_id: str, selected: list[str], edited: dict, **kwargs
    ) -> dict:
        self.session.expire_all()
        return ai_adoption.preview_adoption(
            self.session,
            plan_id=self.plan["id"],
            candidate_id=candidate_id,
            expected_content_version=self.content_version(self.plan["id"]),
            selected_targets=selected,
            edited_candidate=edited,
            **kwargs,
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
    def _pin_split_prompt_to_v2_r1(self, *, custom_process=None):
        from app.local.models import (
            LocalPersonalPromptHead,
            LocalPersonalPromptVersion,
        )

        profile_id = query_scalar(self.db, "SELECT id FROM local_profile")
        begin_immediate(self.session)
        head = self.session.get(
            LocalPersonalPromptHead, (profile_id, "daily_lesson_split")
        )
        version = self.session.get(
            LocalPersonalPromptVersion,
            (profile_id, "daily_lesson_split", head.current_revision),
        )
        v1_bundle = next(
            bundle
            for bundle in PROMPT_BUNDLE_MANIFEST
            if bundle["task_type"] == "daily_lesson_split"
            and bundle["contract_version"] == 2
            and bundle["default_revision"] == 1
        )
        version.based_default_revision = 1
        version.guidance_json = dict(v1_bundle["guidance_defaults_json"])
        version.action = "initial"
        version.rejected_default_revision = None
        if custom_process is not None:
            version.guidance_json = dict(version.guidance_json)
            version.guidance_json["process"] = custom_process
            version.action = "edit"
        head.latest_default_revision = 1
        self.session.commit()

    def _create_split_claim(self, plan_id):
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=plan_id,
            task_type="daily_lesson_split",
            expected_content_version=self.content_version(plan_id),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim, result)
        return claim

    def test_locked_v2_r1_new_task_gets_boundary_without_bundle_change(self):
        self._pin_split_prompt_to_v2_r1()
        claim = self._create_split_claim(self.plan["id"])
        self.assertEqual(claim.contract_version, 2)
        self.assertEqual(claim.default_revision, 1)
        system = json.loads(claim.system_text)
        self.assertIn(
            "正文的最后一个实际教学步骤",
            "\n".join(system["instructions"]),
        )

    def test_locked_v2_r1_custom_text_keeps_boundary_and_custom_guidance(self):
        self._pin_split_prompt_to_v2_r1(
            custom_process="教师自定义过程，保留原样。"
        )
        claim = self._create_split_claim(self.plan["id"])
        self.assertEqual(claim.default_revision, 1)
        system = json.loads(claim.system_text)
        self.assertIn(
            "正文的最后一个实际教学步骤",
            "\n".join(system["instructions"]),
        )
        self.assertEqual(
            system["guidance"]["process"], "教师自定义过程，保留原样。"
        )

    def test_old_task_without_boundary_marker_resumes_without_new_rule(self):
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_lesson_split",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        input_id = query_scalar(
            self.db,
            "SELECT input_id FROM local_ai_tasks WHERE id = ?",
            (result["id"],),
        )
        begin_immediate(self.session)
        input_row = self.session.get(LocalAIInput, input_id)
        self.assertEqual(
            input_row.dependencies_json["split_boundary_revision"], 7
        )
        # Simulate a task frozen by the previous source: no protocol marker.
        payload = dict(input_row.payload_json)
        dependencies = dict(input_row.dependencies_json)
        for key in (
            "split_boundary_revision",
            "source_outline",
            "classroom_process_text",
            "post_lesson_text",
        ):
            payload.pop(key, None)
            dependencies.pop(key, None)
        input_row.payload_json = payload
        input_row.dependencies_json = dependencies
        input_row.dependency_hash = ai_task_service._digest(
            ai_inputs.business_dependency_view(dependencies)
        )
        self.session.commit()
        # Resume/retry preflight must use the stored marker state and not throw
        # or silently add the new boundary instruction.
        ai_task_service._preflight_for_task(
            self.runtime, self.session, result["id"]
        )
        plan_row, content_row = ai_task_service._load_plan_and_content(
            self.session, self.plan["id"]
        )
        self.assertTrue(
            ai_inputs.dependency_matches(
                self.session,
                plan=plan_row,
                content=content_row,
                input_row=input_row,
            )
        )

    def test_frozen_marker_two_task_keeps_the_previous_r2_wire(self):
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_lesson_split",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        input_id = query_scalar(
            self.db,
            "SELECT input_id FROM local_ai_tasks WHERE id = ?",
            (result["id"],),
        )
        begin_immediate(self.session)
        input_row = self.session.get(LocalAIInput, input_id)
        payload = dict(input_row.payload_json)
        dependencies = dict(input_row.dependencies_json)
        payload.pop("source_outline", None)
        payload.pop("classroom_process_text", None)
        payload.pop("post_lesson_text", None)
        dependencies.pop("source_outline", None)
        dependencies.pop("classroom_process_text", None)
        dependencies.pop("post_lesson_text", None)
        dependencies["split_boundary_revision"] = 2
        input_row.payload_json = payload
        input_row.dependencies_json = dependencies
        input_row.dependency_hash = ai_task_service._digest(
            ai_inputs.business_dependency_view(dependencies)
        )
        self.session.commit()
        ai_task_service._preflight_for_task(
            self.runtime, self.session, result["id"]
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        instructions = "\n".join(
            json.loads(claim.system_text)["instructions"]
        )
        self.assertIn("正文内的动作说明", instructions)
        self.assertNotIn("教学变式", instructions)
        self.assertNotIn("温馨提示", instructions)

    def test_frozen_marker_one_task_keeps_the_original_boundary_rule(self):
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_lesson_split",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        input_id = query_scalar(
            self.db,
            "SELECT input_id FROM local_ai_tasks WHERE id = ?",
            (result["id"],),
        )
        begin_immediate(self.session)
        input_row = self.session.get(LocalAIInput, input_id)
        payload = dict(input_row.payload_json)
        dependencies = dict(input_row.dependencies_json)
        payload.pop("source_outline", None)
        payload.pop("classroom_process_text", None)
        payload.pop("post_lesson_text", None)
        dependencies.pop("source_outline", None)
        dependencies.pop("classroom_process_text", None)
        dependencies.pop("post_lesson_text", None)
        dependencies["split_boundary_revision"] = 1
        input_row.payload_json = payload
        input_row.dependencies_json = dependencies
        input_row.dependency_hash = ai_task_service._digest(
            ai_inputs.business_dependency_view(dependencies)
        )
        self.session.commit()
        ai_task_service._preflight_for_task(
            self.runtime, self.session, result["id"]
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        system = json.loads(claim.system_text)
        instructions = "\n".join(system["instructions"])
        self.assertIn("正文的最后一个实际教学步骤", instructions)
        self.assertNotIn("课堂操作限制", instructions)

    def test_pre_adoption_adapt_binds_the_split_candidate_source(self):
        split_id = self.generate("daily_lesson_split", SPLIT_REVIEW)
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
            source_candidate_id=split_id,
        )
        input_id = query_scalar(
            self.db,
            "SELECT input_id FROM local_ai_tasks WHERE id = ?",
            (result["id"],),
        )
        input_row = self.session.get(LocalAIInput, input_id)
        self.assertEqual(
            input_row.payload_json["raw_lesson_plan"], RAW_LESSON
        )
        self.assertEqual(
            input_row.dependencies_json["source_split_candidate_id"],
            split_id,
        )
        self.assertEqual(
            input_row.dependencies_json["adapt_source_revision"], 5
        )
        self.assertEqual(
            input_row.dependencies_json["adapt_protocol"], "stage_v3"
        )

    def test_split_continuation_rejects_no_change(self):
        split_candidate = json.loads(json.dumps(SPLIT_REVIEW))
        split_candidate["group_activity"]["process"] = SAVED_PROCESS
        split_id = self.generate("daily_lesson_split", split_candidate)
        self.assert_generation_rejected(
            "daily_process_adapt",
            {"operation": "no_change"},
            source_candidate_id=split_id,
        )

    def test_merged_split_adoption_binds_a_v3_adapt_candidate(self):
        split_candidate = json.loads(json.dumps(SPLIT_REVIEW))
        split_candidate["group_activity"]["process"] = SAVED_PROCESS
        split_id = self.generate("daily_lesson_split", split_candidate)
        adapt_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用放大镜看看叶脉。",
            },
            source_candidate_id=split_id,
        )
        adapt_process = self.detail(adapt_id)["raw_candidate"]["group_activity"][
            "process"
        ]
        edited = json.loads(json.dumps(split_candidate))
        edited["group_activity"]["process"] = adapt_process

        with self.assertRaises(LocalValidationError):
            self.preview(
                split_id,
                ["group_activity"],
                json.loads(json.dumps(split_candidate)),
                source_adapt_candidate_id=adapt_id,
            )
        with self.assertRaises(LocalValidationError):
            renumbered = json.loads(json.dumps(split_candidate))
            renumbered["group_activity"]["process"] = SAVED_PROCESS.replace(
                "。", "！"
            )
            self.preview(
                split_id,
                ["group_activity"],
                renumbered,
                source_adapt_candidate_id=adapt_id,
            )

        preview = self.preview(
            split_id,
            ["group_activity"],
            edited,
            source_adapt_candidate_id=adapt_id,
        )
        self.adopt(split_id, preview["preview_token"])
        content = self.plan_content()
        self.assertEqual(
            content["adopted_content"]["group_activity"]["process"],
            adapt_process,
        )
        self.assertEqual(
            content["split_baseline"][BASELINE_KEY], SAVED_PROCESS
        )

    def _merged_split_adapt_pair(self):
        split_candidate = json.loads(json.dumps(SPLIT_REVIEW))
        split_candidate["group_activity"]["process"] = SAVED_PROCESS
        split_id = self.generate("daily_lesson_split", split_candidate)
        adapt_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用放大镜看看叶脉。",
            },
            source_candidate_id=split_id,
        )
        adapt_process = self.detail(adapt_id)["raw_candidate"]["group_activity"][
            "process"
        ]
        edited = json.loads(json.dumps(split_candidate))
        edited["group_activity"]["process"] = adapt_process
        return split_candidate, split_id, adapt_id, adapt_process, edited

    def _save_group(self, group: dict, *, raw: str | None = None) -> None:
        content = self.plan_content()
        adopted = json.loads(json.dumps(content["adopted_content"]))
        adopted["group_activity"] = json.loads(json.dumps(group))
        kwargs = {}
        if raw is not None:
            kwargs["raw_lesson_plan"] = raw
        daily_plan_service.save(
            self.session,
            plan_id=self.plan["id"],
            expected_content_version=content["version"],
            adopted_content=adopted,
            **kwargs,
        )

    def test_merged_adoption_after_split_draft_save_still_uses_the_same_source(
        self,
    ):
        split_candidate, split_id, adapt_id, adapt_process, edited = (
            self._merged_split_adapt_pair()
        )
        self._save_group(split_candidate["group_activity"])
        self.assertEqual(self.content_version(self.plan["id"]), 2)
        preview = self.preview(
            split_id,
            ["group_activity"],
            edited,
            source_adapt_candidate_id=adapt_id,
        )
        result = self.adopt(split_id, preview["preview_token"])
        self.assertTrue(result["changed"])
        content = self.plan_content()
        self.assertEqual(
            content["adopted_content"]["group_activity"]["process"],
            adapt_process,
        )
        self.assertEqual(
            content["split_baseline"][BASELINE_KEY], SAVED_PROCESS
        )

    def test_repeating_the_same_merged_adoption_is_a_successful_noop(self):
        _split_candidate, split_id, adapt_id, adapt_process, edited = (
            self._merged_split_adapt_pair()
        )
        first = self.preview(
            split_id,
            ["group_activity"],
            edited,
            source_adapt_candidate_id=adapt_id,
        )
        self.adopt(split_id, first["preview_token"])
        version = self.content_version(self.plan["id"])
        second = self.preview(
            split_id,
            ["group_activity"],
            edited,
            source_adapt_candidate_id=adapt_id,
        )
        result = self.adopt(split_id, second["preview_token"])
        self.assertFalse(result["changed"])
        self.assertEqual(result["content_version"], version)
        self.assertEqual(self.content_version(self.plan["id"]), version)
        content = self.plan_content()
        self.assertEqual(
            content["adopted_content"]["group_activity"]["process"],
            adapt_process,
        )
        self.assertEqual(
            content["split_baseline"][BASELINE_KEY], SAVED_PROCESS
        )

    def test_merged_adoption_after_a_changed_saved_group_is_a_target_change(self):
        split_candidate, split_id, adapt_id, _adapt_process, edited = (
            self._merged_split_adapt_pair()
        )
        changed = json.loads(json.dumps(split_candidate["group_activity"]))
        changed["theme"] = "另一个主题"
        self._save_group(changed)
        with self.assertRaises(LocalAiTargetChanged):
            self.preview(
                split_id,
                ["group_activity"],
                edited,
                source_adapt_candidate_id=adapt_id,
            )

    def test_merged_adoption_after_a_raw_lesson_change_is_source_changed(self):
        split_candidate, split_id, adapt_id, _adapt_process, edited = (
            self._merged_split_adapt_pair()
        )
        self._save_group(
            split_candidate["group_activity"],
            raw=RAW_LESSON + "\n活动延伸\n到户外继续观察。",
        )
        with self.assertRaises(LocalAiSourceChanged):
            self.preview(
                split_id,
                ["group_activity"],
                edited,
                source_adapt_candidate_id=adapt_id,
            )

    def test_merged_split_adoption_rejects_a_foreign_adapt_candidate(self):
        split_candidate = json.loads(json.dumps(SPLIT_REVIEW))
        split_candidate["group_activity"]["process"] = SAVED_PROCESS
        first_split = self.generate("daily_lesson_split", split_candidate)
        second_split = self.generate("daily_lesson_split", split_candidate)
        adapt_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用放大镜看看叶脉。",
            },
            source_candidate_id=first_split,
        )
        with self.assertRaises(LocalValidationError):
            self.preview(
                second_split,
                ["group_activity"],
                split_candidate,
                source_adapt_candidate_id=adapt_id,
            )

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

    def test_body_action_notes_stay_while_post_lesson_appendix_is_not_a_stage(self):
        raw = RAW_LESSON + (
            "\n五、合作展示\n"
            "1. 幼儿两人一组展示。\n"
            "动作说明：教师示范如何面对面站好。\n"
            "2. 同伴互相观看。\n"
            "提示：1. 本环节以简单体验为主。\n"
            "2. 材料每桌两份，不能直接叠放，以免倾倒；完成后可投放到科学区继续探索。\n"
            "\n活动延伸\n"
            "1. 课后可在表演区继续尝试。\n"
            "2. 提醒幼儿收放道具。\n"
            "\n动作说明\n"
            "| 动作 | 要领 |\n"
            "| 站立 | 双脚分开 |\n"
            "| 交换 | 轻声商量 |\n"
        )
        plan = daily_plan_service.create_or_open(
            self.session,
            plan_date=date(2026, 9, 3),
            raw_lesson_plan=raw,
            adopted_content={},
        )[0]
        candidate = {
            "group_activity": {
                "theme": "拾叶",
                "objectives": "1. 观察树叶。\n2. 愿意交流。",
                "preparation": "1. 树叶若干。\n2. 放大镜6个。",
                "key_points": "观察叶片。",
                "difficult_points": "表达发现。",
                "process": (
                    "一、观察\n师：你发现了什么？\n幼：叶子是绿色的。\n"
                    "二、比较\n师：这两片叶子哪里一样？\n幼：都是长长的。\n"
                    "三、合作展示\n1. 幼儿两人一组展示。\n"
                    "动作说明：教师示范如何面对面站好。\n"
                    "2. 同伴互相观看。\n"
                    "提示：1. 本环节以简单体验为主。\n"
                    "2. 材料每桌两份，不能直接叠放，以免倾倒；"
                    "完成后可投放到科学区继续探索。"
                ),
            }
        }
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=plan["id"],
            task_type="daily_lesson_split",
            expected_content_version=plan["current_content_version"],
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        input_id = query_scalar(
            self.db,
            "SELECT input_id FROM local_ai_tasks WHERE id = ?",
            (result["id"],),
        )
        input_payload = self.session.get(LocalAIInput, input_id).payload_json
        self.assertIn(
            "动作说明：教师示范如何面对面站好。",
            input_payload["classroom_process_text"],
        )
        self.assertNotIn(
            "课后可在表演区继续尝试",
            input_payload["classroom_process_text"],
        )
        self.assertIn(
            "活动延伸", input_payload["post_lesson_text"]
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim, result)
        system = json.loads(claim.system_text)
        self.assertIn(
            "课堂操作限制",
            "\n".join(system["instructions"]),
        )
        self.assertIn(
            "教学变式",
            "\n".join(system["instructions"]),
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
                    "candidate_text": json.dumps(candidate, ensure_ascii=False),
                },
                utc_now(),
            )
        )
        candidate_id = query_scalar(
            self.db,
            "SELECT id FROM local_ai_candidates WHERE execution_id = ?",
            (claim.execution_id,),
        )
        self.assertIsNotNone(candidate_id)
        self.session.expire_all()
        detail = ai_candidates.get_candidate(
            self.session, plan_id=plan["id"], candidate_id=candidate_id
        )
        self.assertEqual(detail["raw_candidate"], candidate)
        process = detail["raw_candidate"]["group_activity"]["process"]
        self.assertIn("动作说明：教师示范如何面对面站好。", process)
        self.assertIn("材料每桌两份，不能直接叠放，以免倾倒", process)
        self.assertIn("完成后可投放到科学区继续探索", process)
        self.assertNotIn("课后可在表演区继续尝试", process)
        self.assertNotIn("| 动作 | 要领 |", process)
        self.assertNotIn("五、", process)
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT count(*) FROM local_ai_tasks WHERE daily_plan_id = ?",
                (plan["id"],),
            ),
            1,
        )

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

    def test_new_adapt_input_binds_selected_source_and_source_rule(self):
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        input_id = query_scalar(
            self.db,
            "SELECT input_id FROM local_ai_tasks WHERE id = ?",
            (result["id"],),
        )
        input_row = self.session.get(LocalAIInput, input_id)
        self.assertEqual(
            input_row.payload_json["raw_lesson_plan"], RAW_LESSON
        )
        self.assertEqual(
            input_row.dependencies_json["raw_lesson_plan"], RAW_LESSON
        )
        self.assertEqual(
            input_row.dependencies_json["adapt_source_revision"], 5
        )
        self.assertEqual(
            input_row.dependencies_json["adapt_protocol"], "stage_v3"
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        system = json.loads(claim.system_text)
        self.assertEqual(
            system["output_contract"]["properties"]["operation"]["enum"],
            ["replace", "insert"],
        )
        instructions = "\n".join(system["instructions"])
        self.assertNotIn("无需调整返回 no_change", instructions)
        self.assertIn("不得新增或替换原文、准备和附录中", instructions)
        self.assertIn("未准备的材料或图片", instructions)
        self.assertIn("原有因果关系、动作方向、动作方法", instructions)
        self.assertIn("课堂创编、想象或假设性提问", instructions)
        self.assertIn("足够的课堂练习机会", instructions)
        self.assertIn("开放性问题、猜测和多种可能回答", instructions)
        self.assertIn("附操谱、歌曲、动作说明或图示", instructions)
        self.assertIn("指认、触摸、演示等操作必须有已准备或在场的对象", instructions)
        self.assertIn("核心动作类别", instructions)
        self.assertIn("不得返回 no_change", instructions)
        self.assertIn("必须且只能返回 replace 或 insert", instructions)
        self.assertIn("不得只改环节标题", instructions)

    def test_old_adapt_task_without_source_marker_keeps_old_rule(self):
        result, _created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=self.content_version(self.plan["id"]),
            target_grade="middle",
            request_id=str(uuid.uuid4()),
        )
        input_id = query_scalar(
            self.db,
            "SELECT input_id FROM local_ai_tasks WHERE id = ?",
            (result["id"],),
        )
        begin_immediate(self.session)
        input_row = self.session.get(LocalAIInput, input_id)
        payload = dict(input_row.payload_json)
        dependencies = dict(input_row.dependencies_json)
        for key in ("raw_lesson_plan", "adapt_source_revision"):
            payload.pop(key, None)
            dependencies.pop(key, None)
        # This simulates a task frozen by the previous contract revision:
        # no source-bound v3 marker and the historical stage_v2 protocol.
        dependencies["adapt_protocol"] = "stage_v2"
        input_row.payload_json = payload
        input_row.dependencies_json = dependencies
        input_row.dependency_hash = ai_task_service._digest(
            ai_inputs.business_dependency_view(dependencies)
        )
        self.session.commit()
        ai_task_service._preflight_for_task(
            self.runtime, self.session, result["id"]
        )
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        instructions = "\n".join(
            json.loads(claim.system_text)["instructions"]
        )
        self.assertNotIn("不得新增或替换原文、准备和附录中", instructions)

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
            detail["source"]["dependencies"]["adapt_protocol"], "stage_v3"
        )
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

    def test_format_only_copy_title_only_empty_and_meta_are_rejected(self):
        cases = (
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：再摸一摸树叶！",
            },
            {
                "operation": "replace",
                "step_index": 2,
                "text": "新的观察\n师：再摸一摸树叶。",
            },
            {
                "operation": "replace",
                "step_index": 2,
                "text": "整理\n师：把树叶放回原处。",
            },
            {
                "operation": "replace",
                "step_index": 2,
                "text": "新的环节\n师：再摸一摸树叶。",
            },
            {
                "operation": "replace",
                "step_index": 2,
                "text": "无需调整",
            },
            {
                "operation": "insert",
                "after_step_index": 1,
                "text": "新标题\n师：再摸一摸树叶。",
            },
        )
        for patch in cases:
            with self.subTest(patch=patch):
                self.assert_generation_rejected("daily_process_adapt", patch)

    def test_real_change_and_teaching_quantity_edit_are_accepted(self):
        candidate_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用两片树叶拼一拼。",
            },
        )
        process = self.detail(candidate_id)["raw_candidate"]["group_activity"][
            "process"
        ]
        self.assertIn("两片树叶", process)
        self.assertIn("一、观察\n师：看看树叶。", process)
        self.assertIn("三、整理", process)

    def test_multi_substep_whole_stage_edit_uses_trusted_source_index(self):
        candidate_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": (
                    "观察\n1. 请用放大镜看看叶脉。\n"
                    "师：你看到了什么？\n幼：有一条一条的线。\n"
                    "2. 和同伴说一说。"
                ),
            },
        )
        final_process = self.detail(candidate_id)["raw_candidate"][
            "group_activity"
        ]["process"]
        with self.assertRaises(LocalValidationError):
            self.preview(
                candidate_id,
                ["group_activity.process"],
                {
                    "process_change": {
                        "operation": "replace",
                        "step_index": 1,
                    },
                    "group_activity": {"process": final_process},
                },
            )
        preview = self.preview(
            candidate_id,
            ["group_activity.process"],
            {"process": final_process},
        )
        self.adopt(candidate_id, preview["preview_token"])
        self.assertIn(
            "和同伴说一说",
            self.plan_content()["adopted_content"]["group_activity"]["process"],
        )

    def test_preview_rejects_reverting_or_formatting_the_adapt_result(self):
        candidate_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用放大镜看看叶脉。",
            },
        )
        final_process = self.detail(candidate_id)["raw_candidate"][
            "group_activity"
        ]["process"]
        with self.assertRaises(LocalValidationError):
            self.preview(
                candidate_id,
                ["group_activity.process"],
                {"process": SAVED_PROCESS},
            )
        with self.assertRaises(LocalValidationError):
            self.preview(
                candidate_id,
                ["group_activity.process"],
                {"process": SAVED_PROCESS.replace("。", "！")},
            )
        preview = self.preview(
            candidate_id,
            ["group_activity.process"],
            {"process": final_process},
        )
        self.adopt(candidate_id, preview["preview_token"])
        self.assertIn(
            "放大镜看看叶脉",
            self.plan_content()["adopted_content"]["group_activity"]["process"],
        )

    def test_old_no_change_candidate_cannot_be_adopted_after_reopen(self):
        candidate_id = self.generate(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用放大镜看看叶脉。",
            },
        )
        self.session.expire_all()
        begin_immediate(self.session)
        candidate = self.session.get(LocalAICandidate, candidate_id)
        self.assertIsNotNone(candidate)
        old_candidate = {
            "process_change": {"operation": "no_change"},
            "group_activity": {"process": SAVED_PROCESS},
        }
        candidate.raw_candidate_json = old_candidate
        candidate.candidate_hash = hashlib.sha256(
            canonical_json(old_candidate).encode("utf-8")
        ).hexdigest()
        self.session.commit()
        ai_adoption.reset_tokens()
        with self.assertRaises(LocalValidationError):
            self.preview(
                candidate_id,
                ["group_activity.process"],
                {"process": SAVED_PROCESS},
            )

    def test_normal_manual_save_is_still_a_draft(self):
        content = self.plan_content()
        edited = json.loads(json.dumps(content["adopted_content"]))
        edited["group_activity"]["process"] = edited["group_activity"][
            "process"
        ].replace("。", "！")
        saved = daily_plan_service.save(
            self.session,
            plan_id=self.plan["id"],
            expected_content_version=content["version"],
            adopted_content=edited,
        )
        self.assertEqual(
            saved["current_content_version"], content["version"] + 1
        )

    def test_no_change_is_not_a_valid_new_adaptation(self):
        self.assert_generation_rejected(
            "daily_process_adapt", {"operation": "no_change"}
        )

    def test_copying_the_same_second_stage_is_not_a_valid_new_adaptation(self):
        self.assert_generation_rejected(
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：再摸一摸树叶。",
            },
        )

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
            "daily_process_adapt",
            {
                "operation": "replace",
                "step_index": 2,
                "text": "观察\n师：请用放大镜看看叶脉。",
            },
        )
        old_candidate = {"process": SAVED_PROCESS + "\n师：谢谢树叶。"}
        begin_immediate(self.session)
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
