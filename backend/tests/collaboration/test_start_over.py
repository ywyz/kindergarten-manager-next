"""Teacher start-over on the collaboration service (synthetic, isolated).

Two teachers in the same school publish and confirm; one resets.  The reset must
release *her* links (tokens, membership, own config, private request receipts)
and detach her authorship — while the published body, its versions, the shared
weekly content and the other teacher's records stay exactly as they were, and no
teacher id resolves from the detached row.

Runs against the isolated, already-migrated MySQL 8.4 test database (the same
fixture the library integration class uses) when
``KGM_COLLAB_TEST_DATABASE_URL`` is set; otherwise it is skipped.  Each test
creates its own synthetic school/teachers, so no shared row is reused.
"""

from __future__ import annotations

import os
import threading
import time
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker

from app.collaboration.config import CollaborationSettings
from app.collaboration.library_service import (
    get_activity,
    list_activities,
    publish_activity,
    update_activity,
    withdraw_activity,
)
import app.collaboration.weekly_plan_service as weekly_plan_service_module
from app.collaboration.weekly_plan_service import (
    confirm_weekly_plan,
    get_operation,
    get_weekly_plan,
    save_weekly_plan,
)
from app.collaboration.errors import CollaborationError
from app.collaboration.library_models import LibraryActivity
from app.collaboration.models import (
    Classroom,
    CollaborationOperation,
    School,
    Teacher,
    TeacherClassMembership,
    TeacherGameConfig,
    TeacherToken,
)
from app.collaboration.security import TeacherPrincipal, digest_bearer_token
from app.collaboration.start_over import (
    ANONYMOUS_AUTHOR_LABEL,
    completed_receipt,
    start_over,
)
from app.collaboration.weekly_plan_models import (
    WeeklyPlanConfirmation,
    WeeklyPlanOperation,
    WeeklyPlanWeek,
)
from app.collaboration.class_promotion_models import CollaborationTerm


def _migrated_database_url() -> str:
    return os.environ.get("KGM_COLLAB_TEST_DATABASE_URL", "").strip()


def _settings(url: str) -> CollaborationSettings:
    return CollaborationSettings(
        database_url=url,
        token_pepper=os.environ.get(
            "KGM_COLLAB_TEST_PEPPER", "synthetic-collaboration-pepper-0123456789"
        ),
        preview_secret=os.environ.get(
            "KGM_COLLAB_TEST_PREVIEW", "synthetic-collaboration-preview-0123456789"
        ),
    )


@unittest.skipUnless(
    _migrated_database_url(),
    "set KGM_COLLAB_TEST_DATABASE_URL to an isolated MySQL 8.4 database "
    "already migrated through 0014",
)
class TeacherStartOverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.collaboration.db import create_collaboration_engine

        url = _migrated_database_url()
        cls.settings = _settings(url)
        cls.settings.validate()
        cls.engine = create_collaboration_engine(cls.settings)
        cls.addClassCleanup(cls.engine.dispose)
        cls.Session = sessionmaker(
            bind=cls.engine, autoflush=False, expire_on_commit=False
        )

    def setUp(self):
        self.school_id = uuid4()
        self.teacher_a = uuid4()
        self.teacher_b = uuid4()
        self.class_id = uuid4()
        self.term_id = uuid4()
        now = datetime.now(timezone.utc)
        with self.Session() as session:
            with session.begin():
                # Explicit order: the composite FKs require school -> class ->
                # teacher to exist before the membership row is inserted.
                session.add(School(id=self.school_id, name="合成幼儿园"))
                session.flush()
                session.add(
                    Classroom(
                        id=self.class_id,
                        school_id=self.school_id,
                        display_name="中一班",
                    )
                )
                session.flush()
                session.add_all(
                    [
                        Teacher(
                            id=self.teacher_a,
                            school_id=self.school_id,
                            display_name="甲老师",
                        ),
                        Teacher(
                            id=self.teacher_b,
                            school_id=self.school_id,
                            display_name="乙老师",
                        ),
                    ]
                )
                session.flush()
                session.add(
                    TeacherClassMembership(
                        teacher_id=self.teacher_a,
                        school_id=self.school_id,
                        class_id=self.class_id,
                        selected_at=now,
                        updated_at=now,
                    )
                )
                session.flush()
                # A shared weekly confirmation needs its term and the week row it
                # belongs to (composite FKs on both).
                session.add(
                    CollaborationTerm(
                        id=self.term_id,
                        school_id=self.school_id,
                        name="合成学期",
                        start_date=date(2026, 9, 1),
                        end_date=date(2027, 1, 31),
                    )
                )
                session.flush()
                session.add(
                    WeeklyPlanWeek(
                        class_id=self.class_id,
                        term_id=self.term_id,
                        week_start=date(2026, 9, 7),
                        school_id=self.school_id,
                        version=1,
                        content={},
                    )
                )
                session.flush()

    def _principal(self, teacher_id: UUID, name: str) -> TeacherPrincipal:
        return TeacherPrincipal(
            teacher_id=teacher_id,
            school_id=self.school_id,
            display_name=name,
            school_name="合成幼儿园",
            token_id=uuid4(),
        )

    def test_reset_detaches_her_links_and_keeps_shared_content(self):
        with self.Session() as session:
            with session.begin():
                session.add(
                    TeacherToken(
                        id=uuid4(),
                        teacher_id=self.teacher_a,
                        token_hash="a" * 64,
                    )
                )
                session.flush()
                activity = LibraryActivity(
                    id=uuid4(),
                    school_id=self.school_id,
                    author_teacher_id=self.teacher_a,
                    status="published",
                    current_version_no=1,
                    share_uid="synthetic-share-uid",
                    share_rev=2,
                )
                session.add(activity)
                session.flush()
                confirmation = WeeklyPlanConfirmation(
                    id=uuid4(),
                    school_id=self.school_id,
                    class_id=self.class_id,
                    term_id=self.term_id,
                    week_start=date(2026, 9, 7),
                    confirmation_version=1,
                    version=1,
                    class_name="中一班",
                    grade="middle",
                    term_name="合成学期",
                    content={},
                    confirmed_by=self.teacher_a,
                )
                session.add(confirmation)
                session.flush()
                activity_id = activity.id
                confirmation_id = confirmation.id

        with self.Session() as session:
            counts = start_over(session, self._principal(self.teacher_a, "甲老师"))
        self.assertGreaterEqual(counts["revoked_tokens"], 1)

        with self.Session() as session:
            live = session.scalar(
                select(TeacherToken.revoked_at).where(
                    TeacherToken.teacher_id == self.teacher_a
                )
            )
            # Her tokens cascade away with the account row.
            self.assertIsNone(live, "her tokens must be gone with the account")
            self.assertIsNone(
                session.get(Teacher, self.teacher_a), "her account row is removed"
            )

            row = session.get(LibraryActivity, activity_id)
            self.assertIsNone(row.author_teacher_id, "author id must be detached")
            self.assertEqual(row.author_name_snapshot, ANONYMOUS_AUTHOR_LABEL)
            self.assertIsNone(row.share_uid, "share key must be cleared")
            self.assertIsNone(row.share_rev)
            self.assertEqual(row.current_version_no, 1, "versions are kept")

            conf = session.get(WeeklyPlanConfirmation, confirmation_id)
            self.assertIsNone(conf.confirmed_by, "confirmation must be detached")

            other = session.get(Teacher, self.teacher_b)
            self.assertEqual(other.display_name, "乙老师")

    def test_private_request_receipts_of_the_actor_are_removed(self):
        now = datetime.now(timezone.utc)
        with self.Session() as session:
            with session.begin():
                session.add_all(
                    [
                        WeeklyPlanOperation(
                            actor_teacher_id=self.teacher_a,
                            request_id=uuid4(),
                            school_id=self.school_id,
                            class_id=self.class_id,
                            term_id=self.term_id,
                            week_start=date(2026, 9, 7),
                            kind="save",
                            request_fingerprint="b" * 64,
                            result_json={"synthetic": True},
                            created_at=now,
                        ),
                        WeeklyPlanOperation(
                            actor_teacher_id=self.teacher_b,
                            request_id=uuid4(),
                            school_id=self.school_id,
                            class_id=self.class_id,
                            term_id=self.term_id,
                            week_start=date(2026, 9, 7),
                            kind="save",
                            request_fingerprint="c" * 64,
                            result_json={"synthetic": True},
                            created_at=now,
                        ),
                    ]
                )
        with self.Session() as session:
            start_over(session, self._principal(self.teacher_a, "甲老师"))
        with self.Session() as session:
            actors = session.scalars(
                select(WeeklyPlanOperation.actor_teacher_id)
            ).all()
        self.assertNotIn(self.teacher_a, actors)
        self.assertIn(self.teacher_b, actors)

    def test_a_colleagues_import_receipt_is_voided_but_her_config_survives(self):
        """乙 imported from 甲: her config stays, the import receipt cannot stay.

        The receipt embeds 甲's id inside its result JSON, so keeping it (or
        rewriting it into a "save") would leave the original id behind.  Her own
        config rows and the class facts are separate and untouched.
        """
        now = datetime.now(timezone.utc)
        request_id = uuid4()
        with self.Session() as session:
            with session.begin():
                session.add(
                    WeeklyPlanWeek(
                        class_id=self.class_id,
                        term_id=self.term_id,
                        week_start=date(2026, 9, 14),
                        school_id=self.school_id,
                        version=2,
                        content={"note": "乙的周计划"},
                    )
                )
                session.add(
                    TeacherGameConfig(
                        teacher_id=self.teacher_b,
                        school_id=self.school_id,
                        class_id=self.class_id,
                        version=3,
                        payload={"games": ["乙自己的游戏"]},
                        payload_hash="d" * 64,
                        updated_at=now,
                    )
                )
                session.add(
                    CollaborationOperation(
                        actor_teacher_id=self.teacher_b,
                        request_id=request_id,
                        school_id=self.school_id,
                        class_id=self.class_id,
                        kind="import",
                        request_fingerprint="e" * 64,
                        result_json={
                            "request_id": str(request_id),
                            "source_teacher_id": str(self.teacher_a),
                        },
                        source_teacher_id=self.teacher_a,
                        source_version=1,
                        target_version=3,
                        created_at=now,
                    )
                )
        with self.Session() as session:
            start_over(session, self._principal(self.teacher_a, "甲老师"))
        with self.Session() as session:
            self.assertIsNone(
                session.get(CollaborationOperation, (self.teacher_b, request_id)),
                "the import receipt is voided, not rewritten",
            )
            config = session.scalar(
                select(TeacherGameConfig).where(
                    TeacherGameConfig.teacher_id == self.teacher_b
                )
            )
            self.assertEqual(
                config.payload, {"games": ["乙自己的游戏"]}, "her config is kept"
            )
            self.assertEqual(config.version, 3)
            week = session.scalar(
                select(WeeklyPlanWeek).where(
                    WeeklyPlanWeek.school_id == self.school_id,
                    WeeklyPlanWeek.class_id == self.class_id,
                    WeeklyPlanWeek.term_id == self.term_id,
                    WeeklyPlanWeek.week_start == date(2026, 9, 14),
                )
            )
            self.assertEqual(week.version, 2, "the shared week body is kept")
            # No surviving row of any kind may mention her id in its JSON.
            for row in session.scalars(
                select(CollaborationOperation)
            ).all():
                self.assertNotIn(str(self.teacher_a), str(row.result_json or {}))

    def test_completion_receipt_is_proven_by_the_single_purpose_token(self):
        request_id = uuid4()
        token = "synthetic-start-over-verify-token-0123456789"
        pepper = self.settings.token_pepper
        with self.Session() as session:
            start_over(
                session,
                self._principal(self.teacher_a, "甲老师"),
                request_id=request_id,
                verify_hash=digest_bearer_token(token, pepper),
            )
        with self.Session() as session:
            proven = completed_receipt(
                session,
                request_id=request_id,
                verify_hash=digest_bearer_token(token, pepper),
            )
            wrong = completed_receipt(
                session,
                request_id=request_id,
                verify_hash=digest_bearer_token("wrong-token", pepper),
            )
        self.assertIsNotNone(proven)
        self.assertIsNone(wrong, "a wrong token must not prove anything")

    def test_a_completed_reset_cannot_be_repeated_because_the_account_is_gone(self):
        """After the account row is deleted, a second reset is a clean 404.

        Idempotence for the *desktop* is provided by the identity-free completion
        receipt, not by keeping the account around.
        """
        with self.Session() as session:
            start_over(session, self._principal(self.teacher_a, "甲老师"))
        with self.Session() as session:
            with self.assertRaises(CollaborationError):
                start_over(session, self._principal(self.teacher_a, "甲老师"))

    def test_foreign_school_principal_is_refused(self):
        forged = TeacherPrincipal(
            teacher_id=self.teacher_a,
            school_id=uuid4(),
            display_name="甲老师",
            school_name="别的园",
            token_id=uuid4(),
        )
        with self.Session() as session:
            with self.assertRaises(CollaborationError):
                start_over(session, forged)

    # -- F1-RESET regressions ------------------------------------------------

    WEEK = date(2026, 9, 14)

    def _prepare_weekly(self):
        from app.collaboration.class_promotion_models import ClassPromotionState

        now = datetime.now(timezone.utc)
        with self.Session() as session:
            with session.begin():
                if session.get(ClassPromotionState, self.class_id) is None:
                    session.add(
                        ClassPromotionState(
                            class_id=self.class_id,
                            school_id=self.school_id,
                            class_number=1,
                            base_grade="middle",
                            version=1,
                        )
                    )
                if session.get(TeacherClassMembership, self.teacher_b) is None:
                    session.add(
                        TeacherClassMembership(
                            teacher_id=self.teacher_b,
                            school_id=self.school_id,
                            class_id=self.class_id,
                            membership_generation=uuid4(),
                            selected_at=now,
                            updated_at=now,
                        )
                    )

    def _weekly_content(self, week, text):
        return {
            "days": [
                {
                    "date": week.isoformat(),
                    "morning_talk_topic": f"晨谈{text}",
                    "group_activity_theme": f"活动{text}",
                }
            ],
            "games": {
                "collective_1": {
                    "name": f"游戏{text}",
                    "date": week.isoformat(),
                },
                "collective_2": None,
                "free_choice_1": None,
                "focus_area": None,
            },
        }

    def _activity_payload(self, title):
        return {
            "title": title,
            "age_band": "middle",
            "summary": "合成摘要",
            "tags": ["合成"],
            "teaching_tip": "合成提示",
            "sections": [
                {
                    "section_code": "morning_games",
                    "content": [
                        {
                            "group_kind": "collective",
                            "games": [{"name": "合成游戏"}],
                        }
                    ],
                },
                {"section_code": "morning_talk", "content": {"topic": "合成晨谈"}},
                {"section_code": "group_activity", "content": {"theme": "合成活动"}},
                {
                    "section_code": "post_group_games",
                    "content": [
                        {
                            "context_kind": "area",
                            "games": [{"name": "合成区域游戏"}],
                        }
                    ],
                },
                {
                    "section_code": "afternoon_outdoor",
                    "content": {"area": "操场", "games": [{"name": "合成户外"}]},
                },
            ],
        }

    def _save(self, principal, week, text, expected, request_id=None):
        with self.Session() as session:
            return save_weekly_plan(
                session,
                principal,
                self.class_id,
                self.term_id,
                week,
                request_id=request_id or uuid4(),
                expected_version=expected,
                content=self._weekly_content(week, text),
            )

    def _confirm(self, principal, week, expected, request_id=None):
        with self.Session() as session:
            return confirm_weekly_plan(
                session,
                principal,
                self.class_id,
                self.term_id,
                week,
                request_id=request_id or uuid4(),
                expected_version=expected,
            )

    def _seed_confirmed_by_a(self):
        self._prepare_weekly()
        p_a = self._principal(self.teacher_a, "甲老师")
        p_b = self._principal(self.teacher_b, "乙老师")
        week = self.WEEK
        self._save(p_a, week, "一", 0)
        self._save(p_b, week, "二", 1)
        confirmed = self._confirm(p_a, week, 2)
        return {
            "p_a": p_a,
            "p_b": p_b,
            "week": week,
            "confirmed": confirmed,
        }

    def _create_colleague_receipts(
        self, *, duplicate_confirm=True, confirm_v3=False
    ):
        ctx = self._seed_confirmed_by_a()
        p_b = ctx["p_b"]
        week = ctx["week"]
        b_confirm_req = uuid4()
        confirmed_by_b = None
        if duplicate_confirm:
            replay = self._confirm(p_b, week, 2, b_confirm_req)
            self.assertEqual(replay["confirmed_by"], str(self.teacher_a))
        else:
            b_confirm_req = None
        b_save_req = uuid4()
        saved = self._save(p_b, week, "三", 2, b_save_req)
        self.assertEqual(
            saved["confirmation"]["confirmed_by"], str(self.teacher_a)
        )
        b_confirm_v3_req = None
        if confirm_v3:
            b_confirm_v3_req = uuid4()
            confirmed_by_b = self._confirm(
                p_b, week, 3, b_confirm_v3_req
            )
        return {
            **ctx,
            "b_confirm_req": b_confirm_req,
            "b_save_req": b_save_req,
            "b_confirm_v3_req": b_confirm_v3_req,
            "confirmed_by_b": confirmed_by_b,
        }

    def test_reset_scrubs_colleague_receipts_and_preserves_others(self):
        ctx = self._create_colleague_receipts(confirm_v3=True)
        p_a, p_b, week = ctx["p_a"], ctx["p_b"], ctx["week"]
        b_confirm_v3_req = ctx["b_confirm_v3_req"]
        confirmed_by_b = ctx["confirmed_by_b"]
        with self.Session() as session:
            reqs = [ctx["b_confirm_req"], ctx["b_save_req"], b_confirm_v3_req]
            rows = {
                req: session.get(WeeklyPlanOperation, (self.teacher_b, req))
                for req in reqs
            }
            self.assertTrue(all(rows.values()))
            fingerprints = {req: rows[req].request_fingerprint for req in reqs}
            before = {req: dict(rows[req].result_json) for req in reqs}
            operation_count = session.scalar(
                select(func.count()).select_from(WeeklyPlanOperation).where(
                    WeeklyPlanOperation.actor_teacher_id == self.teacher_b
                )
            )
        with self.Session() as session:
            counts = start_over(session, p_a)
        self.assertGreaterEqual(counts["detached_weekly_confirmations"], 1)
        with self.Session() as session:
            old_conf = session.get(
                WeeklyPlanConfirmation, UUID(ctx["confirmed"]["confirmation_id"])
            )
            new_conf = session.get(
                WeeklyPlanConfirmation, UUID(confirmed_by_b["confirmation_id"])
            )
            self.assertIsNone(old_conf.confirmed_by)
            self.assertEqual(new_conf.confirmed_by, self.teacher_b)
            confirm_row = session.get(
                WeeklyPlanOperation, (self.teacher_b, ctx["b_confirm_req"])
            )
            save_row = session.get(
                WeeklyPlanOperation, (self.teacher_b, ctx["b_save_req"])
            )
            b_row = session.get(
                WeeklyPlanOperation, (self.teacher_b, b_confirm_v3_req)
            )
            self.assertIsNone(confirm_row.result_json["confirmed_by"])
            self.assertIsNone(
                save_row.result_json["confirmation"]["confirmed_by"]
            )
            self.assertEqual(
                b_row.result_json["confirmed_by"], str(self.teacher_b)
            )
            expected_confirm = dict(before[ctx["b_confirm_req"]])
            expected_confirm["confirmed_by"] = None
            expected_save = dict(before[ctx["b_save_req"]])
            expected_save["confirmation"] = dict(
                expected_save["confirmation"]
            )
            expected_save["confirmation"]["confirmed_by"] = None
            self.assertEqual(confirm_row.result_json, expected_confirm)
            self.assertEqual(save_row.result_json, expected_save)
            self.assertEqual(b_row.result_json, before[b_confirm_v3_req])
            for req, row in (
                (ctx["b_confirm_req"], confirm_row),
                (ctx["b_save_req"], save_row),
                (b_confirm_v3_req, b_row),
            ):
                self.assertEqual(row.request_fingerprint, fingerprints[req])
                self.assertEqual(
                    row.result_json["request_id"], before[req]["request_id"]
                )
                self.assertEqual(
                    row.result_json["replayed"], before[req]["replayed"]
                )
                self.assertEqual(
                    row.result_json.get("version"), before[req].get("version")
                )
            self.assertIsNone(
                get_operation(
                    session, p_b, self.class_id, self.term_id, week,
                    ctx["b_confirm_req"],
                )["result"]["confirmed_by"]
            )
            self.assertIsNone(
                get_operation(
                    session, p_b, self.class_id, self.term_id, week,
                    ctx["b_save_req"],
                )["result"]["confirmation"]["confirmed_by"]
            )
            self.assertEqual(
                session.scalar(
                    select(func.count()).select_from(WeeklyPlanOperation).where(
                        WeeklyPlanOperation.actor_teacher_id == self.teacher_b
                    )
                ),
                operation_count,
            )
        replay_confirm = self._confirm(
            p_b, week, 2, ctx["b_confirm_req"]
        )
        replay_save = self._save(
            p_b, week, "三", 2, ctx["b_save_req"]
        )
        self.assertTrue(replay_confirm["replayed"])
        self.assertIsNone(replay_confirm["confirmed_by"])
        self.assertTrue(replay_save["replayed"])
        self.assertIsNone(replay_save["confirmation"]["confirmed_by"])
        with self.Session() as session:
            self.assertEqual(
                session.scalar(
                    select(func.count()).select_from(WeeklyPlanOperation).where(
                        WeeklyPlanOperation.actor_teacher_id == self.teacher_b
                    )
                ),
                operation_count,
            )
            current = get_weekly_plan(
                session, p_b, self.class_id, self.term_id, week
            )
        self.assertEqual(current["version"], 3)
        self.assertEqual(
            current["confirmation"]["confirmed_by"], str(self.teacher_b)
        )

    def test_reset_library_permissions_and_formal_null_models(self):
        from app.collaboration.library_schemas import (
            LibraryActivityDetailOut,
            LibraryActivityListOut,
        )
        from app.collaboration.weekly_plan_schemas import (
            WeeklyConfirmationOut,
            WeeklyOperationOut,
            WeeklyReadOut,
        )
        from app.local import weekly_collaboration_export as export
        from app.local.collaboration_proxy import CollaborationProxy
        from app.local.library_proxy import LibraryQueryIn

        ctx = self._create_colleague_receipts()
        p_a, p_b, week = ctx["p_a"], ctx["p_b"], ctx["week"]
        teacher_c, teacher_d, other_school = uuid4(), uuid4(), uuid4()
        with self.Session() as session:
            with session.begin():
                session.add(School(id=other_school, name="乙园"))
                session.flush()
                session.add_all(
                    [
                        Teacher(id=teacher_c, school_id=self.school_id, display_name="丙"),
                        Teacher(id=teacher_d, school_id=other_school, display_name="丁"),
                    ]
                )
        p_c = TeacherPrincipal(
            teacher_id=teacher_c,
            school_id=self.school_id,
            display_name="丙",
            school_name="合成幼儿园",
            token_id=uuid4(),
        )
        p_d = TeacherPrincipal(
            teacher_id=teacher_d,
            school_id=other_school,
            display_name="丁",
            school_name="乙园",
            token_id=uuid4(),
        )
        with self.Session() as session:
            activity_a = publish_activity(
                session, p_a, self._activity_payload("甲匿名活动")
            )
        with self.Session() as session:
            activity_b = publish_activity(
                session, p_b, self._activity_payload("乙正常活动")
            )
        with self.Session() as session:
            start_over(session, p_a)
        with self.Session() as session:
            self.assertEqual(list_activities(session, p_b)["total"], 2)
            self.assertEqual(list_activities(session, p_c)["total"], 2)
            self.assertEqual(list_activities(session, p_d)["total"], 0)
            anon = get_activity(session, p_c, UUID(activity_a["id"]))
            self.assertIsNone(anon["author_teacher_id"])
            self.assertEqual(anon["author_name"], ANONYMOUS_AUTHOR_LABEL)
            normal = get_activity(session, p_b, UUID(activity_b["id"]))
            self.assertEqual(normal["author_teacher_id"], str(self.teacher_b))
            with self.assertRaises(CollaborationError) as denied_d:
                get_activity(session, p_d, UUID(activity_a["id"]))
            self.assertEqual(
                denied_d.exception.code, "LIBRARY_ACTIVITY_NOT_FOUND"
            )
        for kind in ("update", "withdraw"):
            with self.Session() as action_session:
                with self.assertRaises(CollaborationError) as denied:
                    if kind == "update":
                        update_activity(
                            action_session,
                            p_b,
                            UUID(activity_a["id"]),
                            {
                                **self._activity_payload("乙尝试改"),
                                "expected_version_no": 1,
                            },
                        )
                    else:
                        withdraw_activity(
                            action_session, p_b, UUID(activity_a["id"])
                        )
                self.assertEqual(denied.exception.code, "LIBRARY_NOT_AUTHOR")
        with self.Session() as session:
            week_payload = WeeklyReadOut.model_validate(
                get_weekly_plan(session, p_b, self.class_id, self.term_id, week)
            ).model_dump(mode="json")
            conf_payload = WeeklyConfirmationOut.model_validate(
                weekly_plan_service_module.get_confirmation(
                    session, p_b, self.class_id, self.term_id, week,
                    UUID(ctx["confirmed"]["confirmation_id"]),
                )
            ).model_dump(mode="json")
            confirm_op = WeeklyOperationOut.model_validate(
                get_operation(
                    session, p_b, self.class_id, self.term_id, week,
                    ctx["b_confirm_req"],
                )
            ).model_dump(mode="json")
            save_op = WeeklyOperationOut.model_validate(
                get_operation(
                    session, p_b, self.class_id, self.term_id, week,
                    ctx["b_save_req"],
                )
            ).model_dump(mode="json")
            library_list = LibraryActivityListOut.model_validate(
                list_activities(session, p_b)
            ).model_dump(mode="json")
            library_detail = LibraryActivityDetailOut.model_validate(
                get_activity(session, p_b, UUID(activity_a["id"]))
            ).model_dump(mode="json")
        self.assertIsNone(week_payload["confirmation"]["confirmed_by"])
        self.assertIsNone(conf_payload["confirmed_by"])
        self.assertIsNone(confirm_op["result"]["confirmed_by"])
        self.assertIsNone(save_op["result"]["confirmation"]["confirmed_by"])
        proxy = CollaborationProxy("https://collab.example")
        proxy._token = "synthetic-bearer"

        def send(generation, token, method, path, payload):
            if "/operations/" in path:
                return confirm_op if str(ctx["b_confirm_req"]) in path else save_op
            if "/confirmations/" in path:
                return conf_payload
            if path.startswith("/library/activities/"):
                return library_detail
            if path.startswith("/library/activities"):
                return library_list
            return week_payload

        proxy._send = send  # type: ignore[method-assign]
        self.assertIsNone(
            proxy.weekly(self.class_id, self.term_id, week)
            .confirmation.confirmed_by
        )
        self.assertIsNone(
            proxy.weekly_confirmation(
                self.class_id, self.term_id, week,
                UUID(ctx["confirmed"]["confirmation_id"]),
            )["confirmed_by"]
        )
        self.assertIsNone(
            proxy.weekly_operation(
                self.class_id, self.term_id, week, ctx["b_confirm_req"]
            ).result.confirmed_by
        )
        self.assertIsNone(
            proxy.weekly_operation(
                self.class_id, self.term_id, week, ctx["b_save_req"]
            ).result.confirmation.confirmed_by
        )
        listed = proxy.library_query(LibraryQueryIn(limit=20, offset=0))
        self.assertEqual(listed.total, 2)
        anonymous_item = next(
            item for item in listed.items if item.id == UUID(activity_a["id"])
        )
        self.assertIsNone(anonymous_item.author_teacher_id)
        self.assertIsNone(
            proxy.library_activity(UUID(activity_a["id"])).author_teacher_id
        )
        self.assertIsNone(
            export._WeeklyConfirmation.model_validate(conf_payload).confirmed_by
        )

    def test_reset_failure_rolls_back_state(self):
        ctx = self._create_colleague_receipts(duplicate_confirm=False)
        p_a, p_b, week = ctx["p_a"], ctx["p_b"], ctx["week"]
        token_id = uuid4()
        with self.Session() as session:
            with session.begin():
                session.add(
                    TeacherToken(
                        id=token_id,
                        teacher_id=self.teacher_a,
                        token_hash=uuid4().hex + uuid4().hex,
                    )
                )
        reset_request = uuid4()
        with self.Session() as session:
            fired = {"hit": False}

            def fail_receipt(session, flush_context, objects):
                if any(
                    isinstance(obj, WeeklyPlanConfirmation)
                    and obj.confirmed_by is None
                    for obj in session.dirty
                ):
                    fired["hit"] = True
                    raise RuntimeError("injected reset failure")

            event.listen(session, "before_flush", fail_receipt)
            try:
                with self.assertRaises(RuntimeError):
                    start_over(
                        session, p_a, request_id=reset_request,
                        verify_hash="a" * 64,
                    )
            finally:
                event.remove(session, "before_flush", fail_receipt)
        self.assertTrue(fired["hit"])
        with self.Session() as session:
            self.assertIsNotNone(session.get(Teacher, self.teacher_a))
            self.assertIsNone(session.get(TeacherToken, token_id).revoked_at)
            conf = session.get(
                WeeklyPlanConfirmation, UUID(ctx["confirmed"]["confirmation_id"])
            )
            self.assertEqual(conf.confirmed_by, self.teacher_a)
            self.assertEqual(
                session.get(
                    WeeklyPlanOperation, (self.teacher_b, ctx["b_save_req"])
                ).result_json["confirmation"]["confirmed_by"],
                str(self.teacher_a),
            )
            self.assertEqual(
                get_operation(
                    session, p_b, self.class_id, self.term_id, week,
                    ctx["b_save_req"],
                )["result"]["confirmation"]["confirmed_by"],
                str(self.teacher_a),
            )
            from app.collaboration.start_over import StartOverReceipt

            self.assertIsNone(session.get(StartOverReceipt, str(reset_request)))
            current = get_weekly_plan(
                session, p_b, self.class_id, self.term_id, week
            )
            self.assertEqual(
                current["confirmation"]["confirmed_by"], str(self.teacher_a)
            )

    def _rr_sessionmaker(self):
        url = os.environ["KGM_COLLAB_TEST_DATABASE_URL"].strip()
        engine = create_engine(
            url,
            isolation_level="REPEATABLE READ",
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={
                "charset": "utf8mb4",
                "init_command": (
                    "SET SESSION time_zone = '+00:00', SESSION sql_mode = "
                    "'STRICT_ALL_TABLES,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION'"
                ),
            },
        )
        self.addCleanup(engine.dispose)
        with engine.connect() as connection:
            self.assertEqual(
                connection.exec_driver_sql(
                    "SELECT @@transaction_isolation"
                ).scalar_one(),
                "REPEATABLE-READ",
            )
        return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _run_reset_race(self, kind):
        if kind == "save":
            ctx = self._create_colleague_receipts(duplicate_confirm=False)
            target = "_latest_confirmation"
        else:
            ctx = self._seed_confirmed_by_a()
            target = "_confirmation"
        p_a, p_b, week = ctx["p_a"], ctx["p_b"], ctx["week"]
        RRSession = self._rr_sessionmaker()
        real = getattr(weekly_plan_service_module, target)
        read_old = threading.Event()
        release = threading.Event()
        reset_started = threading.Event()
        results = {}
        gated = {"hit": False}

        if kind == "save":
            def gate(*args, **kwargs):
                value = real(*args, **kwargs)
                if (
                    value is not None
                    and value.confirmed_by == self.teacher_a
                    and not kwargs.get("for_update")
                    and not gated["hit"]
                ):
                    gated["hit"] = True
                    read_old.set()
                    if not release.wait(20):
                        raise RuntimeError("save gate timeout")
                return value

            def op_worker():
                with RRSession() as session:
                    try:
                        results["op"] = save_weekly_plan(
                            session, p_b, self.class_id, self.term_id, week,
                            request_id=uuid4(), expected_version=3,
                            content=self._weekly_content(week, "并发保存"),
                        )
                    except Exception as exc:  # noqa: BLE001
                        results["op_error"] = exc
            op_request = None
        else:
            def gate(row):
                value = real(row)
                if (
                    isinstance(value, dict)
                    and value.get("confirmed_by") == str(self.teacher_a)
                    and not gated["hit"]
                ):
                    gated["hit"] = True
                    read_old.set()
                    if not release.wait(20):
                        raise RuntimeError("confirm gate timeout")
                return value

            op_request = uuid4()

            def op_worker():
                with RRSession() as session:
                    try:
                        results["op"] = confirm_weekly_plan(
                            session, p_b, self.class_id, self.term_id, week,
                            request_id=op_request, expected_version=2,
                        )
                    except Exception as exc:  # noqa: BLE001
                        results["op_error"] = exc

        def reset_worker():
            reset_started.set()
            with RRSession() as session:
                try:
                    results["reset"] = start_over(session, p_a)
                except Exception as exc:  # noqa: BLE001
                    results["reset_error"] = exc

        with patch.object(weekly_plan_service_module, target, side_effect=gate):
            op_thread = threading.Thread(target=op_worker)
            reset_thread = threading.Thread(target=reset_worker)
            op_thread.start()
            try:
                self.assertTrue(read_old.wait(20), "did not read old snapshot")
                reset_thread.start()
                self.assertTrue(reset_started.wait(20))
                time.sleep(0.5)
                blocked = reset_thread.is_alive()
            finally:
                release.set()
                op_thread.join(timeout=30)
                reset_thread.join(timeout=30)
        self.assertFalse(op_thread.is_alive())
        self.assertFalse(reset_thread.is_alive())
        self.assertNotIn("op_error", results, repr(results.get("op_error")))
        self.assertNotIn("reset_error", results, repr(results.get("reset_error")))
        self.assertTrue(blocked, "reset did not serialize on class lock")
        if kind == "save":
            self.assertEqual(results["op"]["version"], 4)
            req = UUID(results["op"]["request_id"])
        else:
            self.assertTrue(results["op"]["replayed"])
            req = op_request
        with self.Session() as session:
            self.assertIsNotNone(
                session.scalar(
                    select(WeeklyPlanConfirmation).where(
                        WeeklyPlanConfirmation.class_id == self.class_id,
                        WeeklyPlanConfirmation.term_id == self.term_id,
                        WeeklyPlanConfirmation.week_start == week,
                        WeeklyPlanConfirmation.confirmed_by.is_(None),
                    )
                )
            )
            row = session.get(WeeklyPlanOperation, (self.teacher_b, req))
            self.assertIsNotNone(row)
            operation = get_operation(
                session, p_b, self.class_id, self.term_id, week, req
            )
            if kind == "save":
                self.assertIsNone(
                    row.result_json["confirmation"]["confirmed_by"]
                )
                self.assertIsNone(
                    operation["result"]["confirmation"]["confirmed_by"]
                )
            else:
                self.assertIsNone(row.result_json["confirmed_by"])
                self.assertIsNone(operation["result"]["confirmed_by"])

    def test_reset_waits_for_concurrent_save_under_rr(self):
        self._run_reset_race("save")

    def test_reset_waits_for_concurrent_duplicate_confirm_under_rr(self):
        self._run_reset_race("confirm")

    def test_concurrent_dual_reset_serializes_without_deadlock(self):
        ctx = self._create_colleague_receipts(
            duplicate_confirm=False, confirm_v3=True
        )
        p_a, p_b = ctx["p_a"], ctx["p_b"]
        barrier = threading.Barrier(2)
        seen = set()
        seen_lock = threading.Lock()

        def before_cursor_execute(
            conn, cursor, statement, parameters, context, executemany
        ):
            normalized = " ".join(statement.lower().split())
            if "from classes" in normalized and "for update" in normalized:
                with seen_lock:
                    first = threading.get_ident() not in seen
                    if first:
                        seen.add(threading.get_ident())
                if first:
                    barrier.wait(timeout=10)

        event.listen(self.engine, "before_cursor_execute", before_cursor_execute)
        results = {}
        request_ids = {}

        def worker(key, principal):
            req = uuid4()
            request_ids[key] = req
            with self.Session() as session:
                try:
                    results[key] = (
                        "ok",
                        start_over(
                            session,
                            principal,
                            request_id=req,
                            verify_hash="a" * 64,
                        ),
                    )
                except Exception as exc:  # noqa: BLE001
                    results[key] = ("error", exc)

        threads = [
            threading.Thread(target=worker, args=("a", p_a)),
            threading.Thread(target=worker, args=("b", p_b)),
        ]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
        finally:
            event.remove(self.engine, "before_cursor_execute", before_cursor_execute)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(
            {key: value[0] for key, value in results.items()},
            {"a": "ok", "b": "ok"},
            repr(results),
        )
        with self.Session() as session:
            self.assertIsNone(session.get(Teacher, self.teacher_a))
            self.assertIsNone(session.get(Teacher, self.teacher_b))
            confirmations = session.scalars(
                select(WeeklyPlanConfirmation).where(
                    WeeklyPlanConfirmation.class_id == self.class_id
                )
            ).all()
            self.assertTrue(confirmations)
            self.assertTrue(
                all(row.confirmed_by is None for row in confirmations)
            )
            from app.collaboration.start_over import StartOverReceipt

            receipts = session.scalars(
                select(StartOverReceipt).where(
                    StartOverReceipt.request_id.in_(
                        [str(req) for req in request_ids.values()]
                    )
                )
            ).all()
            self.assertEqual(len(receipts), 2)


if __name__ == "__main__":
    unittest.main()
