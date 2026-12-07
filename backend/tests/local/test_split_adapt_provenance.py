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

from app.local import ai_candidates, ai_task_service, daily_plan_service
from app.local.ai_provenance import BASELINE_KEY
from tests.local.support import query_rows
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
                "一、展示：看一看。\n1.展示2张图。\n——猜猜看。\n"
                "活动建议：每次邀请2—3组。\n小结：有的叶片细长。\n"
                "二、分组找不同。\n活动建议：每人拿1片。\n小结：分享发现。"
            ),
        }
        self.plan = self.make_plan(raw=self.raw)

    def test_provider_rewrite_is_replaced_by_source_bound_fields(self):
        provider = {"group_activity": dict(self.expected, process="1. 模型改写内容。")}
        candidate_id = self.generate(
            self.plan["id"], "daily_lesson_split", provider
        )
        self.session.expire_all()
        detail = ai_candidates.get_candidate(
            self.session, plan_id=self.plan["id"], candidate_id=candidate_id
        )
        self.assertEqual(detail["raw_candidate"], {"group_activity": self.expected})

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


if __name__ == "__main__":  # pragma: no cover
    import unittest

    unittest.main()
