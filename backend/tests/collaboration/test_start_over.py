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
import unittest
from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.collaboration.config import CollaborationSettings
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
                    WeeklyPlanWeek.week_start == date(2026, 9, 14)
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


if __name__ == "__main__":
    unittest.main()
