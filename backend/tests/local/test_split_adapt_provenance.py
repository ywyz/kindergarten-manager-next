"""Canonical split provenance for the 2026-11-29 inline adapt acceptance.

The teacher accepts the adapted process through the *split* candidate preview
and adoption endpoints (the linked adapt child remains comparison-only).  This
test proves the saved content version carries the generated split baseline and
the adopted split candidate id, while the visible process is the exact chosen
adapt text.  A later ordinary save inherits the baseline and records its own
manual provenance instead of forging AI adoption.
"""

from __future__ import annotations

import json
import uuid
from datetime import date

from app.daily_process_contract import extract_labeled_split_fields, process_stages
from app.local import ai_candidates, ai_task_service, daily_plan_service
from app.local.ai_provenance import BASELINE_KEY
from app.local.base import utc_now
from tests.local.support import execute_sql, query_rows
from tests.local.test_d2_w4_candidates import (
    ADAPT_CANDIDATE,
    SPLIT_CANDIDATE,
    W4Case,
)


class SplitAdaptProvenanceTests(W4Case):
    def setUp(self) -> None:
        super().setUp()
        self.configure_ai()
        self.plan = self.make_plan()

    def test_accept_adapted_process_saves_real_baseline_and_candidate_link(self):
        candidate_id = self.generate(
            self.plan["id"], "daily_lesson_split", SPLIT_CANDIDATE
        )
        chosen = {
            "group_activity": {
                **SPLIT_CANDIDATE["group_activity"],
                "process": ADAPT_CANDIDATE["process"],
            }
        }
        preview = self.preview(
            self.plan["id"],
            candidate_id,
            ["group_activity"],
            chosen,
        )
        adopted = self.adopt(
            self.plan["id"],
            candidate_id,
            preview["preview_token"],
            request_id=str(uuid.uuid4()),
        )
        self.assertEqual(adopted["content_version"], 2)

        content = self.plan_content(self.plan["id"])
        self.assertEqual(
            content["adopted_content"]["group_activity"]["process"],
            ADAPT_CANDIDATE["process"],
        )
        self.assertEqual(
            content["split_baseline"],
            {BASELINE_KEY: SPLIT_CANDIDATE["group_activity"]["process"]},
        )
        provenance = query_rows(
            self.runtime.db_path,
            "SELECT baseline_candidate_id, adopted_candidate_id, "
            "selected_targets_json FROM local_daily_plan_ai_provenance "
            "WHERE content_id = ?",
            (content["id"],),
        )
        self.assertEqual(len(provenance), 1)
        self.assertEqual(provenance[0]["baseline_candidate_id"], candidate_id)
        self.assertEqual(provenance[0]["adopted_candidate_id"], candidate_id)
        self.assertEqual(
            json.loads(provenance[0]["selected_targets_json"]),
            {"group_activity": True},
        )

        # A later ordinary save keeps the canonical baseline but is a manual
        # version, not a second AI adoption.
        saved = self.save_content(
            self.plan["id"], 2, content["adopted_content"]
        )
        self.assertEqual(saved["current_content_version"], 3)
        content = self.plan_content(self.plan["id"])
        self.assertEqual(
            content["split_baseline"],
            {BASELINE_KEY: SPLIT_CANDIDATE["group_activity"]["process"]},
        )
        provenance = query_rows(
            self.runtime.db_path,
            "SELECT baseline_candidate_id, adopted_candidate_id "
            "FROM local_daily_plan_ai_provenance WHERE content_id = ?",
            (content["id"],),
        )
        self.assertEqual(provenance[0]["baseline_candidate_id"], candidate_id)
        self.assertIsNone(provenance[0]["adopted_candidate_id"])

        # Reopen/history exposes the same business process and baseline.
        self.session.expire_all()
        reopened = daily_plan_service.get_plan(
            self.session, plan_id=self.plan["id"]
        )
        self.assertEqual(
            reopened["content"]["adopted_content"]["group_activity"]["process"],
            ADAPT_CANDIDATE["process"],
        )
        self.assertEqual(
            reopened["content"]["split_baseline"][BASELINE_KEY],
            SPLIT_CANDIDATE["group_activity"]["process"],
        )

    def test_revision_task_carries_exact_instruction_and_linked_split_source(self):
        candidate_id = self.generate(
            self.plan["id"], "daily_lesson_split", SPLIT_CANDIDATE
        )
        instruction = "先把观察步骤写清楚，再写记录"
        task, created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=1,
            target_grade="middle",
            request_id=str(uuid.uuid4()),
            source_candidate_id=candidate_id,
            revision_instruction=instruction,
        )
        self.assertTrue(created)
        input_row = query_rows(
            self.runtime.db_path,
            "SELECT payload_json, dependencies_json FROM local_ai_inputs "
            "WHERE id = (SELECT input_id FROM local_ai_tasks WHERE id = ?)",
            (task["id"],),
        )[0]
        payload = json.loads(input_row["payload_json"])
        dependencies = json.loads(input_row["dependencies_json"])
        self.assertEqual(payload["revision_instruction"], instruction)
        self.assertEqual(payload["process_source"], SPLIT_CANDIDATE["group_activity"]["process"])
        self.assertEqual(dependencies["source_split_candidate_id"], candidate_id)
        self.assertEqual(dependencies["revision_instruction"], instruction)
        self.assertEqual(
            dependencies["split_baseline"],
            {BASELINE_KEY: SPLIT_CANDIDATE["group_activity"]["process"]},
        )
        self.assertTrue(dependencies["pre_adoption_split"])


class WordTemplateSplitProvenanceTests(W4Case):
    """Synthetic Word-template lesson through the real finalize/adopt chain."""

    B = "\uf06c\t"
    D = "\uf0d8\t"

    def setUp(self) -> None:
        super().setUp()
        self.configure_ai()
        b, d = self.B, self.D
        self.raw = (
            "树叶的形状\n中班 科学&语言\n\n"
            "活动目标\n"
            f"{b}辨认叶片。\n{b}愿意观察。\n{b}与同伴交流。\n\n"
            "活动重难点\n"
            f"{b}重点：比较叶片。\n{b}难点：说出不同。\n\n"
            "活动准备\n"
            f"{b}课件准备：《叶片》PPT。\n\n"
            "活动过程\n"
            "一、展示：看一看。\n"
            "1.展示2张图。\n"
            "——猜猜看。\n"
            f"{d}活动建议：每次邀请2—3组。\n"
            "小结：有的叶片细长。\n"
            "二、分组找不同。\n"
            f"{d}活动建议：每人拿1片。\n"
            "小结：分享发现。\n"
        )
        self.expected = {
            "theme": "树叶的形状",
            "objectives": "辨认叶片。\n愿意观察。\n与同伴交流。",
            "preparation": "课件准备：《叶片》PPT。",
            "key_points": "比较叶片。",
            "difficult_points": "说出不同。",
            "process": (
                "一、展示：看一看。\n1.展示2张图。\n师：猜猜看。\n"
                "活动建议：每次邀请2—3组。\n小结：有的叶片细长。\n"
                "二、分组找不同。\n活动建议：每人拿1片。\n小结：分享发现。"
            ),
        }
        self.plan = self.make_plan(raw=self.raw)

    def test_provider_rewrite_is_kept_for_teacher_review(self):
        # 2026-12-09: the split result is the model's review draft.  Labelled
        # source sections no longer replace a differing provider process.
        provider = {"group_activity": dict(self.expected, process="1. 模型改写内容。")}
        candidate_id = self.generate(
            self.plan["id"], "daily_lesson_split", provider
        )
        self.session.expire_all()
        detail = ai_candidates.get_candidate(
            self.session, plan_id=self.plan["id"], candidate_id=candidate_id
        )
        self.assertEqual(detail["raw_candidate"], provider)

    def test_source_bound_candidate_can_be_previewed_and_adopted(self):
        candidate_id = self.generate(
            self.plan["id"],
            "daily_lesson_split",
            {"group_activity": self.expected},
        )
        expected = {"group_activity": self.expected}
        preview = self.preview(
            self.plan["id"], candidate_id, ["group_activity"], expected
        )
        self.adopt(self.plan["id"], candidate_id, preview["preview_token"])
        content = self.plan_content(self.plan["id"])
        self.assertEqual(content["adopted_content"]["group_activity"], self.expected)
        self.assertEqual(
            content["split_baseline"][BASELINE_KEY], self.expected["process"]
        )


class ExplicitStageAdaptChainTests(W4Case):
    """Synthetic explicit-stage patch through finalize, adoption and reopen."""

    RAW = (
        "树叶拼贴\n中班 美术&科学\n\n"
        "活动目标\n\uf06c\t观察树叶的形状和颜色。\n"
        "\uf06c\t尝试用树叶拼贴图案。\n\uf06c\t愿意介绍自己的作品。\n\n"
        "活动准备\n课件准备：《树叶拼贴》PPT。\n材料准备：树叶、胶棒、卡纸。\n\n"
        "活动过程\n"
        "一、导入\n1.出示树叶。\n小结：树叶有不同形状。\n"
        "二、创作\n1.选择树叶。\n2.粘贴。\n"
        "三、整理\n1.收材料。\n\n"
        "温馨提示\n活动后及时洗手。\n"
    )

    def setUp(self) -> None:
        super().setUp()
        self.configure_ai()
        self.plan = self.make_plan(raw=self.RAW)
        # The explicit-stage tests use a realistic six-column review draft for
        # this synthetic lesson; the new split path stores it verbatim instead
        # of backfilling from the raw labels.
        self.split_fields = extract_labeled_split_fields(self.RAW)
        self.assertIsNotNone(self.split_fields)
        self.split_candidate_id = self.generate(
            self.plan["id"],
            "daily_lesson_split",
            {"group_activity": self.split_fields},
        )
        preview = self.preview(
            self.plan["id"],
            self.split_candidate_id,
            ["group_activity"],
            {"group_activity": self.split_fields},
        )
        self.adopt(
            self.plan["id"], self.split_candidate_id, preview["preview_token"]
        )
        self.assertEqual(self.content_version(self.plan["id"]), 2)

    def _create_explicit_task(self, instruction):
        task, created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=2,
            target_grade="middle",
            request_id=str(uuid.uuid4()),
            revision_instruction=instruction,
        )
        self.assertTrue(created)
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(self.session, claim, utc_now())
        )
        return task, claim

    def test_split_finalize_keeps_a_faithful_formatted_process(self):
        raw = (
            "树叶拼贴\n中班 美术&科学\n\n"
            "活动目标\n\uf06c\t观察树叶的形状和颜色。\n"
            "\uf06c\t尝试用树叶拼贴图案。\n\uf06c\t愿意介绍自己的作品。\n\n"
            "活动准备\n课件准备：《树叶拼贴》PPT。\n"
            "材料准备：树叶、胶棒、卡纸。\n\n"
            "活动过程\n"
            "一、导入\n1.出示树叶。\n"
            "——师幼提问（预设回答）：树叶像什么？\n"
            "小结：树叶有不同形状。\n"
            "二、创作\n1.选择树叶。\n师：你想拼什么？\n"
            "幼：我想拼小鱼。\n2.粘贴。\n"
            "三、整理\n1.收材料。\n\n温馨提示\n活动后及时洗手。\n"
        )
        plan = self.make_plan(plan_date=date(2026, 9, 3), raw=raw)
        fields = extract_labeled_split_fields(raw)
        self.assertIsNotNone(fields)
        formatted = (
            "一、导入\n1.出示树叶。\n师：树叶像什么？\n幼：像小船。\n"
            "小结：树叶有不同形状。\n\n"
            "二、创作\n1.选择树叶。\n师：你想拼什么？\n"
            "幼：我想拼小鱼。\n2.粘贴。\n\n"
            "三、整理\n1.收材料。"
        )
        candidate_id = self.generate(
            plan["id"],
            "daily_lesson_split",
            {"group_activity": dict(fields, process=formatted)},
        )
        self.session.expire_all()
        detail = ai_candidates.get_candidate(
            self.session, plan_id=plan["id"], candidate_id=candidate_id
        )
        self.assertEqual(
            detail["raw_candidate"]["group_activity"]["process"], formatted
        )

    def test_explicit_replace_saves_adopts_and_reopens(self):
        instruction = "【修改环节:2】把创作改成合作拼贴"
        task, claim = self._create_explicit_task(instruction)
        payload = query_rows(
            self.runtime.db_path,
            "SELECT payload_json FROM local_ai_inputs WHERE id = ?",
            (claim.input_id,),
        )[0]
        self.assertEqual(
            json.loads(payload["payload_json"])["revision_instruction"], instruction
        )
        wire = ai_task_service.adapt_wire_payload(claim.payload)
        self.assertEqual(wire["operation"], "replace")
        self.assertEqual(wire["step_index"], 2)
        self.assertEqual(
            wire["target_step"], "创作\n1.选择树叶。\n2.粘贴。"
        )
        self.assertNotIn("一、导入", json.dumps(wire, ensure_ascii=False))
        self.assertNotIn("三、整理", json.dumps(wire, ensure_ascii=False))

        patch = {
            "operation": "replace",
            "step_index": 2,
            "text": (
                "创作\n1.两人合作拼贴。\n师：先商量再贴。\n"
                "幼：我们贴一棵树。\n2.一起检查。"
            ),
        }
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(patch, ensure_ascii=False),
                },
                utc_now(),
            )
        )
        candidate_id = query_rows(
            self.runtime.db_path,
            "SELECT id FROM local_ai_candidates WHERE execution_id = ?",
            (claim.execution_id,),
        )[0]["id"]
        self.session.expire_all()
        candidate = ai_candidates.get_candidate(
            self.session, plan_id=self.plan["id"], candidate_id=candidate_id
        )
        expected_process = (
            "一、导入\n1.出示树叶。\n小结：树叶有不同形状。\n"
            "二、创作\n1.两人合作拼贴。\n师：先商量再贴。\n"
            "幼：我们贴一棵树。\n2.一起检查。\n"
            "三、整理\n1.收材料。"
        )
        self.assertEqual(
            candidate["raw_candidate"]["process"], expected_process
        )
        preview = self.preview(
            self.plan["id"],
            candidate_id,
            ["group_activity.process"],
            {"process": expected_process},
        )
        self.adopt(self.plan["id"], candidate_id, preview["preview_token"])
        content = self.plan_content(self.plan["id"])
        self.assertEqual(
            content["adopted_content"]["group_activity"]["process"],
            expected_process,
        )
        self.assertEqual(
            content["split_baseline"][BASELINE_KEY], self.split_fields["process"]
        )
        self.session.expire_all()
        reopened = daily_plan_service.get_plan(
            self.session, plan_id=self.plan["id"]
        )
        self.assertEqual(
            reopened["content"]["adopted_content"]["group_activity"]["process"],
            expected_process,
        )

    def test_explicit_no_change_or_wrong_index_never_becomes_success(self):
        for instruction, patch in (
            ("【修改环节:2】改成合作", {"operation": "no_change"}),
            (
                "【修改环节:2】改成合作",
                {"operation": "replace", "step_index": 1, "text": "导入\n1.改。"},
            ),
        ):
            with self.subTest(instruction=instruction, patch=patch):
                self.session.expire_all()
                task, claim = self._create_explicit_task(instruction)
                ai_task_service.finalize_success(
                    self.session,
                    claim,
                    {
                        "kind": "success",
                        "candidate_text": json.dumps(patch, ensure_ascii=False),
                    },
                    utc_now(),
                )
                row = query_rows(
                    self.runtime.db_path,
                    "SELECT status FROM local_ai_tasks WHERE id = ?",
                    (task["id"],),
                )[0]
                self.assertNotEqual(row["status"], "succeeded")
                count = query_rows(
                    self.runtime.db_path,
                    "SELECT count(*) AS n FROM local_ai_candidates WHERE task_id = ?",
                    (task["id"],),
                )[0]["n"]
                self.assertEqual(count, 0)
                # Clear any retry_wait so the next subtest can create a task.
                execute_sql(
                    self.runtime.db_path,
                    "UPDATE local_ai_tasks SET status='cancelled' WHERE id=?",
                    (task["id"],),
                )


class CopyrightPreambleSplitChainTests(W4Case):
    """End-to-end split/adapt for the synthetic copyright-preamble template."""

    RAW = (
        "\n"
        "本内容为【演示机构】原创出品，仅供教学参考，未经授权不得复制或转载。\n"
        "　　　　　　演示出版中心 演示教育基金项目\n"
        "\n"
        "秋天的树叶\n"
        "中班 美术&科学\n"
        "\n"
        "活动目标\n"
        "\uf06c\t能观察树叶的形状和颜色。\n"
        "\uf06c\t尝试用树叶拼贴图案。\n"
        "\uf06c\t愿意介绍自己的作品。\n"
        "\n"
        "活动准备\n"
        "\uf06c\t课件准备：《树叶拼贴》PPT。\n"
        "\uf06c\t材料准备：各种树叶、胶棒、卡纸。\n"
        "\n"
        "活动过程\n"
        "\uf06c\t先请幼儿观察树叶的形状和颜色，说一说自己看到了什么。\n"
        "——提问（预设回答）：树叶像什么？（像小船。）\n"
        "小结：树叶有不同形状。\n"
        "\uf0d8\t活动建议：引导幼儿观察叶脉。\n"
        "\uf06c\t再请幼儿选择喜欢的树叶，尝试拼贴一个图案。\n"
        "——提问（预设回答）：你想拼什么？（我想拼小鱼。）\n"
        "小结：每个作品都不一样。\n"
        "\uf06c\t然后请幼儿介绍自己的作品，说一说用了哪些树叶。\n"
        "1. 先想好要拼的图案。\n"
        "2. 选择合适的树叶。\n"
        "1）先摆一摆。\n"
        "2）再贴一贴。\n"
        "3. 和同伴说一说。\n"
        "\uf0d8\t活动建议：提醒幼儿胶棒不要涂太多。\n"
        "\uf06c\t最后把材料送回原处，和同伴一起整理桌面。\n"
        "小结：材料回到原处，桌面干干净净。\n"
        "\n"
        "温馨提示\n活动后及时洗手。\n"
        "活动延伸\n◆区域活动\n美工区继续拼贴。\n"
        "日常活动\n散步时观察树叶。\n"
    )

    def setUp(self) -> None:
        super().setUp()
        self.configure_ai()
        self.plan = self.make_plan(raw=self.RAW)
        # Keep the source-layout formatter's own contract coverage, but feed
        # its result to the new AI path as an explicit model draft: the task
        # itself no longer backfills or rejects by source difference.
        self.split_fields = extract_labeled_split_fields(self.RAW)
        self.assertIsNotNone(self.split_fields)
        self.split_candidate_id = self.generate(
            self.plan["id"],
            "daily_lesson_split",
            {"group_activity": self.split_fields},
        )

    def test_split_and_explicit_stage_three_use_the_same_four_stages(self):
        process = self.split_fields["process"]
        self.assertTrue(process.startswith("一、先请幼儿观察树叶"))
        for marker in ("二、再请幼儿", "三、然后请幼儿", "四、最后把材料"):
            self.assertIn(marker, process)
        self.assertIn("师：树叶像什么？", process)
        self.assertIn("幼：像小船。", process)
        self.assertNotIn("温馨提示", process)
        stages = process_stages(process)
        self.assertEqual(len(stages), 4)
        preview = self.preview(
            self.plan["id"],
            self.split_candidate_id,
            ["group_activity"],
            {"group_activity": self.split_fields},
        )
        self.adopt(
            self.plan["id"], self.split_candidate_id, preview["preview_token"]
        )
        self.assertEqual(self.content_version(self.plan["id"]), 2)

        instruction = "【修改环节:3】补充幼儿介绍作品"
        task, created = ai_task_service.create_task(
            self.session,
            plan_id=self.plan["id"],
            task_type="daily_process_adapt",
            expected_content_version=2,
            target_grade="middle",
            request_id=str(uuid.uuid4()),
            revision_instruction=instruction,
        )
        self.assertTrue(created)
        claim = ai_task_service.claim_next(
            self.runtime, now=utc_now(), started_ticks=1
        )
        self.assertIsNotNone(claim)
        self.assertTrue(
            ai_task_service.commit_dispatch_mark(self.session, claim, utc_now())
        )
        target = stages[2]
        patch = {
            "operation": "replace",
            "step_index": 3,
            "text": target.body + "\n师：请和同伴说一说你的作品。",
        }
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {
                    "kind": "success",
                    "candidate_text": json.dumps(patch, ensure_ascii=False),
                },
                utc_now(),
            )
        )
        candidate_id = query_rows(
            self.runtime.db_path,
            "SELECT id FROM local_ai_candidates WHERE execution_id = ?",
            (claim.execution_id,),
        )[0]["id"]
        self.session.expire_all()
        candidate = ai_candidates.get_candidate(
            self.session, plan_id=self.plan["id"], candidate_id=candidate_id
        )
        final_process = candidate["raw_candidate"]["process"]
        final_stages = process_stages(final_process)
        self.assertEqual(len(final_stages), 4)
        for index in (0, 1, 3):
            self.assertEqual(final_stages[index].body, stages[index].body)
        self.assertIn("师：请和同伴说一说你的作品。", final_process)


if __name__ == "__main__":  # pragma: no cover
    import unittest

    unittest.main()
