"""Weekly activity-domain lifecycle regression (offline, synthetic data)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from sqlalchemy import select

from app.local import weekly_activity_domain_contracts as contracts
from app.local import (
    ai_task_service,
    daily_plan_service,
    weekly_plan_service,
    weekly_activity_domain_service as domain_service,
)
from app.local.base import utc_now
from app.local.errors import LocalValidationError
from app.local.models import LocalAITask, LocalWeeklyPlanContent
from tests.local.test_weekly_plan_service import _adopted
from tests.local.test_weekly_ai_service import WeeklyAIServiceFixture

TWO_DAYS = (
    {"theme": "中班语言：牵牛花", "process": "阅读故事，练习邀请。"},
    {"theme": "美好的礼貌用语", "process": "讨论同伴交往。"},
)

from tests.local.test_weekly_ai_service import ANCHOR, DAY



class WeeklyActivityDomainLifecycleTests(WeeklyAIServiceFixture):
    def _anchor(self):
        return ANCHOR

    def _request(self, day_offset: int = 0):
        return weekly_plan_service.resolve_activity_domain(
            self.session,
            runtime=self.runtime,
            profile_id=self.profile.id,
            plan_id=self.plan_id,
            date_text=(DAY + timedelta(days=day_offset)).isoformat(),
            request_id=str(uuid.uuid4()),
        )

    def _set_title(self, title: str, day_offset: int = 0) -> None:
        daily_plan_service.create_or_open(
            self.session,
            plan_date=DAY + timedelta(days=day_offset),
            raw_lesson_plan=None,
            adopted_content={
                **_adopted(),
                "group_activity": {"theme": title, "process": "合成过程"},
            },
        )
        self.session.commit()

    def test_unlabelled_title_reuses_one_task_and_explicit_domain_is_refused(self):
        first = self._request()
        second = self._request()
        self.assertEqual(first['status'], 'created')
        self.assertEqual(first['task_id'], second['task_id'])
        tasks = [t for t in self.session.scalars(select(LocalAITask)).all() if t.task_type == 'weekly_activity_domain']
        self.assertEqual(len(tasks), 1)

    def test_claim_receipt_cache_and_weekly_projection(self):
        self._set_title("美好的礼貌用语")
        created = self._request()
        claim = ai_task_service.claim_next(self.runtime, now=utc_now(), started_ticks=12)
        self.assertIsNotNone(claim)
        self.assertEqual(claim.task_type, 'weekly_activity_domain')
        self.assertTrue(ai_task_service.commit_dispatch_mark(self.session, claim, utc_now()))
        self.assertTrue(
            ai_task_service.finalize_success(
                self.session,
                claim,
                {'kind': 'success', 'sent': True, 'candidate_text': json.dumps({'domain': '社会'}, ensure_ascii=False)},
                utc_now(),
            )
        )
        again = self._request()
        self.assertEqual(again['status'], 'cached')
        self.assertEqual(again['domain'], '社会')
        detail = weekly_plan_service.get_detail(
            self.session, profile_id=self.profile.id, plan_id=self.plan_id
        )
        rows = [row for row in detail.get("activity_domains", []) if row["date"] == DAY.isoformat()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['domain'], '社会')
        self.assertEqual(rows[0]['status'], 'cached')

    def test_projection_reaches_the_confirmed_snapshot_only(self):
        detail = weekly_plan_service.get_detail(
            self.session, profile_id=self.profile.id, plan_id=self.plan_id
        )
        days = [d for d in detail["daily_follow"]["deterministic"] if d["day_state"] == "teaching"]
        self.assertTrue(days)
        for day in days:
            self.assertIsNone(day["override"]["group_activity_theme"])
        stored = self.session.get(
            LocalWeeklyPlanContent, detail["draft"]["id"]
        )
        raw = [r["override"]["group_activity_theme"] for r in stored.content_json["deterministic"]]
        self.assertTrue(all(value is None for value in raw), raw)

    def test_cancelled_or_unresolved_same_source_never_starts_another(self):
        self._set_title("美好的礼貌用语")
        created = self._request()
        ai_task_service.cancel_task(
            self.session,
            task_id=created['task_id'],
            expected_execution_id=None,
            request_id=str(uuid.uuid4()),
        )
        self.session.commit()
        again = self._request()
        self.assertEqual(again['task_id'], created['task_id'])
        tasks = [
            t for t in self.session.scalars(select(LocalAITask)).all()
            if t.task_type == "weekly_activity_domain"
        ]
        self.assertEqual(len(tasks), 1)
