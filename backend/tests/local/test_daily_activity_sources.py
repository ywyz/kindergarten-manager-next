"""Local daily-plan activity-source provenance (2026-11-29 library).

Real local SQLite + HTTP.  The remote library is not started here; these tests
verify the local half: the exact version-bound source rows written in the same
transaction as content, overlay/inherit semantics for old clients, section
emptiness filtering, history restore copying, and backup preservation.  Only
synthetic ids and content are used.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import date

from app.local import daily_plan_service
from app.local.backup_snapshot import SnapshotService
from tests.local.support import (
    LocalTestCase,
    StaticCalendarProvider,
    calendar_provider,
    query_rows,
    query_scalar,
)
from tests.local.test_d2_w4_candidates import (
    DEFAULT_RAW,
    OTHER_CANDIDATE,
    SPLIT_CANDIDATE,
    W4Case,
)

GROUP_CONTENT = {
    "theme": "科学：会吸的铁",
    "objectives": "发现磁铁能吸铁。",
    "preparation": "磁铁、铁钉、木片。",
    "key_points": "观察吸引现象。",
    "difficult_points": "记录发现。",
    "process": "1. 猜一猜\n2. 试一试",
}
TALK_CONTENT = {"topic": "今天的天气", "questions": "你看到了什么？"}
ADOPTED = {
    "morning_talk": TALK_CONTENT,
    "group_activity": GROUP_CONTENT,
    "post_group_games": [
        {
            "context_kind": "area",
            "area": "美工区",
            "games": [{"name": "搭桥"}],
            "focus_guidance": "美工区",
            "objectives": "合作搭建。",
            "guidance": "观察连接方式。",
            "support_strategy": "提供辅助材料。",
        }
    ],
}


class DailyActivitySourceTests(LocalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(calendar_provider(StaticCalendarProvider()))
        self.server = self.start_server()
        self.client = self.server.client()
        self.initialize(self.client)
        self.db = self.server.runtime.db_path

    def create(self, body: dict | None = None):
        payload = {"plan_date": "2026-09-01"}
        payload.update(body or {})
        return self.client.post("/api/daily-plans", payload)

    def rows(self, plan_id: str, version: int | None = None) -> list[dict]:
        sql = (
            "SELECT content_version, section_code, activity_id, version_no "
            "FROM local_daily_plan_activity_sources WHERE daily_plan_id = ?"
        )
        params: tuple = (plan_id,)
        if version is not None:
            sql += " AND content_version = ?"
            params += (version,)
        sql += " ORDER BY content_version, section_code"
        return query_rows(self.db, sql, params)

    def test_create_overlay_inherit_clear_and_old_data(self):
        status, plan = self.create(
            {
                "adopted_content": ADOPTED,
                "activity_sources": {
                    "group_activity": {
                        "activity_id": "activity-group-0001",
                        "version_no": 2,
                    },
                    # No morning_games content in this create: it must not
                    # leave a provenance row for an empty section.
                    "morning_games": {
                        "activity_id": "activity-morning-0001",
                        "version_no": 1,
                    },
                },
            }
        )
        self.assertEqual(status, 201, plan)
        plan_id = plan["id"]
        # Sources never leak into adopted_content (Word/AI/share read this).
        self.assertNotIn("activity_sources", plan["content"]["adopted_content"])
        self.assertEqual(
            self.rows(plan_id),
            [
                {
                    "content_version": 1,
                    "section_code": "group_activity",
                    "activity_id": "activity-group-0001",
                    "version_no": 2,
                }
            ],
        )

        # An old client omits the field entirely: the current source follows
        # the new content version.
        status, saved = self.client.patch(
            f"/api/daily-plans/{plan_id}",
            {
                "expected_content_version": 1,
                "adopted_content": {
                    **ADOPTED,
                    "reflection": "第一次活动很顺利。",
                },
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(
            [
                (row["content_version"], row["section_code"])
                for row in self.rows(plan_id)
            ],
            [(1, "group_activity"), (2, "group_activity")],
        )

        # A new client sends only the section it actually applied: other
        # inherited sources stay, and the new one is linked to this version.
        status, saved = self.client.patch(
            f"/api/daily-plans/{plan_id}",
            {
                "expected_content_version": 2,
                "adopted_content": {
                    **ADOPTED,
                    "reflection": "第一次活动很顺利。",
                },
                "activity_sources": {
                    "morning_talk": {
                        "activity_id": "activity-talk-0001",
                        "version_no": 3,
                    }
                },
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(
            [
                (row["content_version"], row["section_code"], row["activity_id"])
                for row in self.rows(plan_id, 3)
            ],
            [
                (3, "group_activity", "activity-group-0001"),
                (3, "morning_talk", "activity-talk-0001"),
            ],
        )

        # An explicit null removes one source without touching the other.
        status, saved = self.client.patch(
            f"/api/daily-plans/{plan_id}",
            {
                "expected_content_version": 3,
                "adopted_content": {
                    **ADOPTED,
                    "reflection": "第一次活动很顺利。",
                },
                "activity_sources": {"group_activity": None},
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(
            [row["section_code"] for row in self.rows(plan_id, 4)],
            ["morning_talk"],
        )

        # Clearing the section content drops its inherited source even when
        # the client sends no activity_sources field at all.
        status, saved = self.client.patch(
            f"/api/daily-plans/{plan_id}",
            {
                "expected_content_version": 4,
                "adopted_content": {"group_activity": GROUP_CONTENT},
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(self.rows(plan_id, 5), [])

        # Invalid overlays are 422 and append no version/source bytes.
        before = query_scalar(
            self.db,
            "SELECT current_content_version FROM local_daily_plans WHERE id = ?",
            (plan_id,),
        )
        cases = [
            {"unknown_section": {"activity_id": "x", "version_no": 1}},
            {"group_activity": {"activity_id": "", "version_no": 1}},
            {"group_activity": {"activity_id": "x", "version_no": 0}},
            {"group_activity": {"activity_id": "x", "version_no": True}},
            {"group_activity": {"activity_id": "x", "version_no": 1, "extra": 1}},
        ]
        for overlay in cases:
            with self.subTest(overlay=overlay):
                status, result = self.client.patch(
                    f"/api/daily-plans/{plan_id}",
                    {
                        "expected_content_version": before,
                        "activity_sources": overlay,
                    },
                )
                self.assertEqual(status, 422, result)
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(
            query_scalar(
                self.db,
                "SELECT current_content_version FROM local_daily_plans WHERE id = ?",
                (plan_id,),
            ),
            before,
        )

        # A plan created and saved without any source keeps working and writes
        # no provenance rows (pre-feature local data path).
        status, old = self.create(
            {"plan_date": "2026-09-02", "adopted_content": ADOPTED}
        )
        self.assertEqual(status, 201, old)
        status, old_saved = self.client.patch(
            f"/api/daily-plans/{old['id']}",
            {
                "expected_content_version": 1,
                "raw_lesson_plan": "旧数据没有来源。",
            },
        )
        self.assertEqual(status, 200, old_saved)
        self.assertEqual(self.rows(old["id"]), [])

    def test_identical_content_can_record_a_new_source_version(self):
        status, plan = self.create({"adopted_content": ADOPTED})
        self.assertEqual(status, 201, plan)
        status, saved = self.client.patch(
            f"/api/daily-plans/{plan['id']}",
            {
                # Text is byte-identical to version 1; only provenance changes.
                "expected_content_version": 1,
                "adopted_content": ADOPTED,
                "activity_sources": {
                    "group_activity": {
                        "activity_id": "activity-identical-0001",
                        "version_no": 9,
                    }
                },
            },
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["current_content_version"], 2)
        self.assertEqual(
            self.rows(plan["id"], 2),
            [
                {
                    "content_version": 2,
                    "section_code": "group_activity",
                    "activity_id": "activity-identical-0001",
                    "version_no": 9,
                }
            ],
        )

    def test_sparse_untouched_subsection_keeps_missing_fields(self):
        sparse = {
            "morning_games": [
                {
                    "group_kind": "collective",
                    "games": [{"name": "旧集体游戏"}],
                    "shared_objectives": "旧集体目标",
                    "focus_guidance": "旧集体指导",
                },
                {
                    "group_kind": "free_choice",
                    "games": [{"name": "旧自选游戏"}],
                    "guidance_points": "旧自选要点",
                },
            ],
            "group_activity": {
                "theme": "旧主题",
                "preparation": "旧准备",
            },
        }
        status, plan = self.create({"adopted_content": sparse})
        self.assertEqual(status, 201, plan)
        content = plan["content"]["adopted_content"]
        group_ids = [
            group["group_id"] for group in content["morning_games"]
        ]
        game_ids = [
            game["game_id"]
            for group in content["morning_games"]
            for game in group["games"]
        ]
        self.assertNotIn("guidance_points", content["morning_games"][0])
        self.assertEqual(
            content["morning_games"][1].get("focus_guidance"), None
        )
        # Echo the exact stored subtree (including ids) while changing an
        # unrelated section; sparse optional fields stay absent.
        content["group_activity"]["preparation"] = "改后准备"
        status, saved = self.client.patch(
            f"/api/daily-plans/{plan['id']}",
            {
                "expected_content_version": 1,
                "adopted_content": content,
            },
        )
        self.assertEqual(status, 200, saved)
        saved_content = saved["content"]["adopted_content"]
        self.assertEqual(
            [group["group_id"] for group in saved_content["morning_games"]],
            group_ids,
        )
        self.assertEqual(
            [
                game["game_id"]
                for group in saved_content["morning_games"]
                for game in group["games"]
            ],
            game_ids,
        )
        self.assertNotIn("guidance_points", saved_content["morning_games"][0])
        self.assertNotIn("focus_guidance", saved_content["morning_games"][1])
        self.assertEqual(
            saved_content["group_activity"]["preparation"], "改后准备"
        )

    def test_history_restore_copies_sources_and_backup_keeps_them(self):
        status, plan = self.create(
            {
                "adopted_content": ADOPTED,
                "activity_sources": {
                    "group_activity": {
                        "activity_id": "activity-history-0001",
                        "version_no": 7,
                    }
                },
            }
        )
        self.assertEqual(status, 201, plan)
        plan_id = plan["id"]
        status, v2 = self.client.patch(
            f"/api/daily-plans/{plan_id}",
            {
                "expected_content_version": 1,
                "adopted_content": {**ADOPTED, "reflection": "后来补写的反思"},
            },
        )
        self.assertEqual(status, 200, v2)

        status, preview = self.client.post(
            f"/api/daily-plans/{plan_id}/history/preview-restore",
            {
                "source_content_version": 1,
                "expected_content_version": 2,
            },
        )
        self.assertEqual(status, 200, preview)
        status, restored = self.client.post(
            f"/api/daily-plans/{plan_id}/history/restore",
            {
                "request_id": str(uuid.uuid4()),
                "preview_token": preview["preview_token"],
                "expected_content_version": 2,
            },
        )
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["content_version"], 3)
        self.assertEqual(
            [
                (
                    row["content_version"],
                    row["section_code"],
                    row["activity_id"],
                    row["version_no"],
                )
                for row in self.rows(plan_id, 3)
            ],
            [
                (
                    3,
                    "group_activity",
                    "activity-history-0001",
                    7,
                )
            ],
        )
        # Restoring is a new local version; the old versions keep their rows.
        self.assertEqual(
            len(self.rows(plan_id, 1)), 1, "history v1 keeps its source"
        )
        self.assertEqual(
            len(self.rows(plan_id, 2)), 1, "v2 inherited its source"
        )

        # Complete backup/verify preserves the source table rows byte-for-byte
        # in the copied database; no plaintext sidecar is needed.
        service = SnapshotService(
            self.server.runtime,
            app_version="activity-source-test",
            source_identity={"fixture": "daily-activity-sources"},
        )
        package = self.tmp_root / "activity-sources.kgmbackup"
        service.create(
            package,
            password=None,
            cancel=threading.Event(),
        )
        verified = service.verify(
            package, password=None, cancel=threading.Event()
        )
        connection = sqlite3.connect(str(verified.database_path))
        try:
            rows = connection.execute(
                "SELECT content_version, section_code, activity_id, version_no "
                "FROM local_daily_plan_activity_sources "
                "WHERE daily_plan_id = ? ORDER BY content_version",
                (plan_id,),
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(
            rows,
            [
                (1, "group_activity", "activity-history-0001", 7),
                (2, "group_activity", "activity-history-0001", 7),
                (3, "group_activity", "activity-history-0001", 7),
            ],
        )


class AiAdoptionActivitySourceTests(W4Case):
    """AI adoption preserves provenance for untouched imported sections."""

    def setUp(self) -> None:
        super().setUp()
        self.configure_ai()
        self.plan, _created = daily_plan_service.create_or_open(
            self.session,
            plan_date=date(2026, 9, 2),
            raw_lesson_plan=DEFAULT_RAW,
            adopted_content=ADOPTED,
            activity_sources={
                "group_activity": {
                    "activity_id": "activity-ai-group-0001",
                    "version_no": 1,
                },
                "morning_talk": {
                    "activity_id": "activity-ai-talk-0001",
                    "version_no": 2,
                },
                "post_group_games": {
                    "activity_id": "activity-ai-post-0001",
                    "version_no": 3,
                },
            },
        )
        self.plan_id = self.plan["id"]

    def sources(self, version: int) -> dict[str, tuple[str, int]]:
        return {
            row["section_code"]: (row["activity_id"], row["version_no"])
            for row in query_rows(
                self.db,
                "SELECT section_code, activity_id, version_no "
                "FROM local_daily_plan_activity_sources "
                "WHERE daily_plan_id = ? AND content_version = ?",
                (self.plan_id, version),
            )
        }

    def test_ai_adoption_clears_replaced_and_keeps_disjoint_sources(self):
        self.assertEqual(
            self.sources(1),
            {
                "group_activity": ("activity-ai-group-0001", 1),
                "morning_talk": ("activity-ai-talk-0001", 2),
                "post_group_games": ("activity-ai-post-0001", 3),
            },
        )

        split_id = self.generate(
            self.plan_id, "daily_lesson_split", SPLIT_CANDIDATE
        )
        preview = self.preview(
            self.plan_id, split_id, ["group_activity"], SPLIT_CANDIDATE
        )
        self.adopt(self.plan_id, split_id, preview["preview_token"])
        self.assertEqual(
            self.sources(2),
            {
                "morning_talk": ("activity-ai-talk-0001", 2),
                "post_group_games": ("activity-ai-post-0001", 3),
            },
            "the AI-replaced collective activity source is cleared; disjoint imports survive",
        )

        other_id = self.generate(
            self.plan_id, "daily_other_activities", OTHER_CANDIDATE
        )
        preview = self.preview(
            self.plan_id, other_id, ["morning_talk"], OTHER_CANDIDATE
        )
        self.adopt(self.plan_id, other_id, preview["preview_token"])
        self.assertEqual(
            self.sources(3),
            {"post_group_games": ("activity-ai-post-0001", 3)},
            "only the AI-replaced morning talk source is cleared",
        )
        self.assertEqual(
            self.plan_content(self.plan_id)["adopted_content"]["morning_talk"][
                "topic"
            ],
            OTHER_CANDIDATE["morning_talk"]["topic"],
        )
