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

from app.local import ai_task_service, daily_plan_service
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


if __name__ == "__main__":  # pragma: no cover
    import unittest

    unittest.main()
