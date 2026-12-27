"""P3.5 old-reset guard on the isolated garden_links extension.

The optional companion table exists ONLY in a brand-new isolated database
where migrations_collaboration/isolated/0016_garden_link.sql is applied
after 0001..0015.  The old reset refuses a linked stable teacher (409
GARDEN_LINKED, no receipt, no deletion), keeps the frozen 0015 contract
when the table is absent, and serializes link and reset on the same
Teacher row lock.

Set ``KGM_GARDEN_LINK_TEST_URL`` to a fresh empty isolated MySQL 8.4
database URL for the extension class; ``KGM_COLLAB_TEST_DATABASE_URL``
points at an already migrated 0015-only database for the no-extension
class.  Tests never drop or clear any table.
"""

from __future__ import annotations

import os
import secrets
import threading
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.collaboration.class_promotion_models import CollaborationTerm
from app.collaboration.errors import CollaborationError
from app.collaboration.garden_link import (
    garden_link_state,
    link_garden_teacher,
)
from app.collaboration.library_models import LibraryActivity
from app.collaboration.models import (
    Classroom,
    School,
    Teacher,
    TeacherClassMembership,
    TeacherGameConfig,
    TeacherToken,
)
from app.collaboration.security import TeacherPrincipal
from app.collaboration.start_over import (
    StartOverReceipt,
    completed_receipt,
    start_over,
)
from app.collaboration.weekly_plan_models import (
    WeeklyPlanConfirmation,
    WeeklyPlanWeek,
)

REPO = Path(__file__).resolve().parents[3]
MYSQL_DIR = REPO / "backend" / "migrations_collaboration" / "mysql"
ISOLATED_SQL = (
    REPO / "backend" / "migrations_collaboration" / "isolated" / "0016_garden_link.sql"
)


def _link_url() -> str:
    return os.environ.get("KGM_GARDEN_LINK_TEST_URL", "").strip()


def _legacy_url() -> str:
    return os.environ.get("KGM_COLLAB_TEST_DATABASE_URL", "").strip()


def _install_extension_database(engine) -> None:
    """Install the frozen 0001..0015 chain, then the isolated 0016 table."""

    from app.collaboration.legacy import _statements

    with engine.begin() as conn:
        for path in sorted(MYSQL_DIR.glob("*.sql")):
            for statement in _statements(path.read_text(encoding="utf-8-sig")):
                conn.exec_driver_sql(statement)
        for statement in _statements(ISOLATED_SQL.read_text(encoding="utf-8")):
            conn.exec_driver_sql(statement)


def _fresh_engine(url: str):
    parsed = make_url(url)
    if parsed.drivername != "mysql+pymysql" or parsed.host not in ("127.0.0.1", "localhost"):
        raise AssertionError("isolated MySQL loopback required")
    engine = create_engine(url, hide_parameters=True, isolation_level="READ COMMITTED")
    with engine.connect() as conn:
        version = str(conn.scalar(text("SELECT VERSION()")))
        tables = int(conn.scalar(text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE()")))
    if not version.startswith("8.4."):
        raise AssertionError("MySQL 8.4 required")
    if tables != 0:
        raise AssertionError("fresh empty isolated database required")
    return engine


@unittest.skipUnless(
    _link_url(),
    "set KGM_GARDEN_LINK_TEST_URL to a fresh empty isolated MySQL 8.4 database",
)
class GardenLinkResetGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = _fresh_engine(_link_url())
        _install_extension_database(cls.engine)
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
                session.add(School(id=self.school_id, name="合成幼儿园"))
                session.flush()
                session.add(Classroom(id=self.class_id,
                                      school_id=self.school_id,
                                      display_name="中一班"))
                session.flush()
                session.add_all([
                    Teacher(id=self.teacher_a, school_id=self.school_id,
                            display_name="甲老师"),
                    Teacher(id=self.teacher_b, school_id=self.school_id,
                            display_name="乙老师"),
                ])
                session.flush()
                for teacher in (self.teacher_a, self.teacher_b):
                    session.add(TeacherClassMembership(
                        teacher_id=teacher, school_id=self.school_id,
                        class_id=self.class_id, selected_at=now,
                        updated_at=now))
                session.flush()
                session.add(CollaborationTerm(
                    id=self.term_id, school_id=self.school_id, name="合成学期",
                    start_date=date(2026, 9, 1), end_date=date(2027, 1, 31)))
                session.flush()
                session.add(WeeklyPlanWeek(
                    class_id=self.class_id, term_id=self.term_id,
                    week_start=date(2026, 9, 7), school_id=self.school_id,
                    version=1, content={}))
                session.flush()

    def _principal(self, teacher_id, name):
        return TeacherPrincipal(
            teacher_id=teacher_id, school_id=self.school_id,
            display_name=name, school_name="合成幼儿园", token_id=uuid4())

    def _seed_private_and_shared(self, teacher_id, label, seq=1):
        token_id = uuid4()
        with self.Session() as session:
            with session.begin():
                session.add(TeacherToken(id=token_id, teacher_id=teacher_id,
                                         token_hash=secrets.token_hex(32)))
                session.flush()
                activity = LibraryActivity(
                    id=uuid4(), school_id=self.school_id,
                    author_teacher_id=teacher_id, status="published",
                    current_version_no=1,
                    share_uid="synthetic-share-" + secrets.token_hex(8),
                    share_rev=2)
                session.add(activity)
                session.flush()
                confirmation = WeeklyPlanConfirmation(
                    id=uuid4(), school_id=self.school_id,
                    class_id=self.class_id, term_id=self.term_id,
                    week_start=date(2026, 9, 7), confirmation_version=seq,
                    version=seq, class_name="中一班", grade="middle",
                    term_name="合成学期", content={},
                    confirmed_by=teacher_id)
                session.add(confirmation)
                session.flush()
                session.add(TeacherGameConfig(
                    teacher_id=teacher_id, school_id=self.school_id,
                    class_id=self.class_id, version=1,
                    payload={"label": label},
                    payload_hash="a" * 64))
                session.flush()
                return token_id, activity.id, confirmation.id

    def _reset(self, teacher_id, name, **kwargs):
        with self.Session() as session:
            return start_over(session, self._principal(teacher_id, name),
                              **kwargs)

    def _link(self, teacher_id, account):
        with self.Session() as session:
            return link_garden_teacher(
                session, teacher_id=teacher_id,
                school_id=self.school_id, site="S1", kindergarten="甲园",
                account=account)

    def test_linked_reset_refuses_without_receipt(self):
        token_id, activity_id, confirmation_id = self._seed_private_and_shared(
            self.teacher_a, "a")
        self._link(self.teacher_a, "alice")
        request_id = uuid4()
        with self.assertRaises(CollaborationError) as caught:
            self._reset(self.teacher_a, "甲老师",
                       request_id=request_id, verify_hash="v" * 64)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "GARDEN_LINKED")
        with self.Session() as session:
            teacher = session.get(Teacher, self.teacher_a)
            self.assertIsNotNone(teacher)
            self.assertIsNone(teacher.deleted_at)
            self.assertIsNone(session.get(TeacherToken, token_id).revoked_at)
            self.assertIsNotNone(session.get(TeacherClassMembership,
                                             self.teacher_a))
            self.assertIsNotNone(session.get(
                TeacherGameConfig,
                (self.teacher_a, self.school_id, self.class_id)))
            self.assertEqual(session.get(LibraryActivity,
                                         activity_id).author_teacher_id,
                             self.teacher_a)
            self.assertEqual(session.get(WeeklyPlanConfirmation,
                                         confirmation_id).confirmed_by,
                             self.teacher_a)
            self.assertIsNone(session.get(StartOverReceipt, str(request_id)))
            self.assertIsNotNone(garden_link_state(session, self.teacher_a))
        with self.Session() as session:
            self.assertIsNone(completed_receipt(
                session, request_id=request_id, verify_hash="v" * 64))

    def test_linked_refusal_keeps_original_number_unused(self):
        # A linked teacher is refused with 409 GARDEN_LINKED and the
        # original request number is never consumed: no receipt exists and
        # the completion proof stays unknown.  This round has no unbind
        # path at all.
        self._seed_private_and_shared(self.teacher_a, "a")
        self._link(self.teacher_a, "alice")
        request_id = uuid4()
        with self.assertRaises(CollaborationError) as caught:
            self._reset(self.teacher_a, "甲老师",
                       request_id=request_id, verify_hash="p" * 64)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "GARDEN_LINKED")
        with self.Session() as session:
            self.assertIsNone(session.get(StartOverReceipt, str(request_id)))
            self.assertIsNone(completed_receipt(
                session, request_id=request_id, verify_hash="p" * 64))
            self.assertIsNotNone(garden_link_state(session, self.teacher_a))
            self.assertIsNotNone(session.get(Teacher, self.teacher_a))
        from app.collaboration import garden_link
        self.assertFalse(hasattr(garden_link, "unlink_garden_teacher"))
        self.assertFalse(hasattr(garden_link, "unlink"))
    def test_completed_receipt_original_number_and_replay(self):
        # Without a link the frozen 0015 contract applies: a committed reset
        # stores its receipt; the same original number and proof prove
        # completion, a wrong proof proves nothing, and the deleted account
        # row turns a repeat into a clean 404 (never re-executed even for a
        # wrong proof).
        self._seed_private_and_shared(self.teacher_a, "a")
        request_id = uuid4()
        with self.Session() as session:
            counts = start_over(session,
                                self._principal(self.teacher_a, "甲老师"),
                                request_id=request_id, verify_hash="p" * 64)
        self.assertGreaterEqual(counts["revoked_tokens"], 1)
        with self.Session() as session:
            self.assertIsNone(session.get(Teacher, self.teacher_a))
            self.assertEqual(completed_receipt(
                session, request_id=request_id,
                verify_hash="p" * 64), counts)
            self.assertIsNone(completed_receipt(
                session, request_id=request_id, verify_hash="x" * 64))
        with self.assertRaises(CollaborationError) as gone:
            self._reset(self.teacher_a, "甲老师",
                       request_id=request_id, verify_hash="x" * 64)
        self.assertEqual(gone.exception.status_code, 404)
        # A re-created account with the same stable id replaying the SAME
        # original number returns the stored counts and is never deleted a
        # second time; a wrong proof refuses without side effects.
        with self.Session() as session:
            with session.begin():
                session.add(Teacher(id=self.teacher_a,
                                    school_id=self.school_id,
                                    display_name="甲老师再建"))
        with self.Session() as session:
            replay = start_over(session,
                                self._principal(self.teacher_a, "甲老师"),
                                request_id=request_id, verify_hash="p" * 64)
        self.assertEqual(replay, counts)
        with self.Session() as session:
            self.assertIsNotNone(session.get(Teacher, self.teacher_a))
        with self.assertRaises(CollaborationError) as again:
            self._reset(self.teacher_a, "甲老师",
                       request_id=request_id, verify_hash="x" * 64)
        self.assertEqual(again.exception.code, "START_OVER_REQUEST_MISMATCH")
        with self.Session() as session:
            self.assertIsNotNone(session.get(Teacher, self.teacher_a))


    def test_reset_first_then_link_refused(self):
        self._seed_private_and_shared(self.teacher_b, "b")
        request_id = uuid4()
        with self.Session() as session:
            start_over(session, self._principal(self.teacher_b, "乙老师"),
                       request_id=request_id, verify_hash="q" * 64)
        with self.Session() as session:
            self.assertIsNone(session.get(Teacher, self.teacher_b))
        with self.assertRaises(CollaborationError) as refused:
            self._link(self.teacher_b, "bob")
        self.assertEqual(refused.exception.status_code, 404)
        self.assertEqual(refused.exception.code, "TEACHER_NOT_FOUND")
        with self.Session() as session:
            self.assertIsNone(garden_link_state(session, self.teacher_b))

    def test_concurrent_link_and_reset_serialize(self):
        for round_no in range(3):
            teacher = uuid4()
            with self.Session() as session:
                with session.begin():
                    session.add(Teacher(id=teacher, school_id=self.school_id,
                                        display_name="并发老师%d" % round_no))
            self._seed_private_and_shared(teacher, "c%d" % round_no,
                                          seq=round_no + 1)
            barrier = threading.Barrier(2, timeout=15)
            outcome = {}

            def do_link():
                own = self.Session()
                try:
                    barrier.wait(timeout=15)
                    link_garden_teacher(
                        own, teacher_id=teacher, school_id=self.school_id,
                        site="S1", kindergarten="甲园",
                        account="carol%d" % round_no)
                    outcome["link"] = "linked"
                except CollaborationError as exc:
                    outcome["link"] = "refused:" + exc.code
                except Exception as exc:
                    outcome["link"] = "error:" + type(exc).__name__
                finally:
                    own.close()

            def do_reset():
                own = self.Session()
                try:
                    barrier.wait(timeout=15)
                    start_over(own, self._principal(teacher, "并发老师"),
                               request_id=uuid4(), verify_hash="r" * 64)
                    outcome["reset"] = "reset"
                except CollaborationError as exc:
                    outcome["reset"] = "refused:" + exc.code
                except Exception as exc:
                    outcome["reset"] = "error:" + type(exc).__name__
                finally:
                    own.close()

            threads = [threading.Thread(target=do_link),
                       threading.Thread(target=do_reset)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            self.assertFalse([thread for thread in threads
                              if thread.is_alive()])
            self.assertIn(outcome["reset"],
                          ("reset", "refused:GARDEN_LINKED"))
            self.assertIn(outcome["link"],
                          ("linked", "refused:TEACHER_NOT_FOUND"))
            self.assertNotEqual(outcome["reset"] == "reset",
                                outcome["link"] == "linked")
            with self.Session() as session:
                teacher_row = session.get(Teacher, teacher)
                state = garden_link_state(session, teacher)
                if outcome["reset"] == "reset":
                    self.assertIsNone(teacher_row)
                    self.assertIsNone(state)
                else:
                    self.assertIsNotNone(teacher_row)
                    self.assertIsNotNone(state)

    def test_colleague_shared_history_terminal_state(self):
        token_a, activity_a, confirmation_a = self._seed_private_and_shared(
            self.teacher_a, "a", seq=1)
        token_b, activity_b, confirmation_b = self._seed_private_and_shared(
            self.teacher_b, "b", seq=2)
        self._link(self.teacher_a, "alice")
        # The colleague B is not linked: her reset succeeds and never
        # touches A's link, rows or shared history.
        with self.Session() as session:
            counts = start_over(session, self._principal(self.teacher_b, "乙老师"),
                                request_id=uuid4(), verify_hash="s" * 64)
        self.assertGreaterEqual(counts["revoked_tokens"], 1)
        with self.Session() as session:
            self.assertIsNone(session.get(Teacher, self.teacher_b))
            detached = session.get(LibraryActivity, activity_b)
            self.assertIsNotNone(detached)
            self.assertIsNone(detached.author_teacher_id)
            self.assertEqual(session.get(LibraryActivity,
                                         activity_a).author_teacher_id,
                             self.teacher_a)
            self.assertEqual(session.get(WeeklyPlanConfirmation,
                                         confirmation_a).confirmed_by,
                             self.teacher_a)
            self.assertIsNone(session.get(WeeklyPlanConfirmation,
                                          confirmation_b).confirmed_by)
            self.assertIsNotNone(session.get(Teacher, self.teacher_a))
            self.assertIsNone(session.get(TeacherToken, token_a).revoked_at)
            self.assertIsNotNone(garden_link_state(session, self.teacher_a))
            self.assertIsNotNone(session.get(
                TeacherGameConfig,
                (self.teacher_a, self.school_id, self.class_id)))
        with self.assertRaises(CollaborationError) as caught:
            self._reset(self.teacher_a, "甲老师",
                       request_id=uuid4(), verify_hash="t" * 64)
        self.assertEqual(caught.exception.code, "GARDEN_LINKED")


    def test_protected_list_refuses_without_marker_row(self):
        token_id, _, _ = self._seed_private_and_shared(self.teacher_a, "pl1")
        request_id = uuid4()
        with self.Session() as session:
            session.info["garden_protected_teachers"] = {
                self.teacher_a.hex, str(self.teacher_b).upper()}
            with self.assertRaises(CollaborationError) as caught:
                start_over(session, self._principal(self.teacher_a, "甲老师"),
                           request_id=request_id, verify_hash="z" * 64)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "GARDEN_LINKED")
        with self.Session() as session:
            self.assertIsNone(session.get(StartOverReceipt, str(request_id)))
            self.assertIsNotNone(session.get(Teacher, self.teacher_a))
            self.assertIsNone(session.get(TeacherToken, token_id).revoked_at)
            self.assertIsNotNone(session.get(TeacherClassMembership,
                                             self.teacher_a))
            self.assertIsNone(garden_link_state(session, self.teacher_a))

    def test_protected_list_other_teacher_does_not_block(self):
        self._seed_private_and_shared(self.teacher_a, "pl2")
        request_id = uuid4()
        with self.Session() as session:
            session.info["garden_protected_teachers"] = {
                self.teacher_b.hex}
            counts = start_over(session,
                                self._principal(self.teacher_a, "甲老师"),
                                request_id=request_id, verify_hash="y" * 64)
        self.assertGreaterEqual(counts["revoked_tokens"], 1)
        with self.Session() as session:
            self.assertIsNone(session.get(Teacher, self.teacher_a))
            self.assertIsNotNone(session.get(StartOverReceipt,
                                             str(request_id)))

    def test_protected_list_malformed_refuses_safely(self):
        token_id, _, _ = self._seed_private_and_shared(self.teacher_a, "pl3")
        for bad in ({"not-a-teacher-id"}, "abc"):
            request_id = uuid4()
            with self.Session() as session:
                session.info["garden_protected_teachers"] = bad
                with self.assertRaises(CollaborationError) as caught:
                    start_over(session,
                               self._principal(self.teacher_a, "甲老师"),
                               request_id=request_id,
                               verify_hash="w" * 64)
            self.assertEqual(caught.exception.code, "GARDEN_PROTECT_INVALID")
            with self.Session() as session:
                self.assertIsNone(session.get(StartOverReceipt,
                                              str(request_id)))
                self.assertIsNotNone(session.get(Teacher, self.teacher_a))
                self.assertIsNone(
                    session.get(TeacherToken, token_id).revoked_at)


    def test_protected_list_frozenset_and_bad_containers(self):
        token_id, _, _ = self._seed_private_and_shared(self.teacher_a, "pl4")
        request_id = uuid4()
        with self.Session() as session:
            session.info["garden_protected_teachers"] = frozenset(
                [self.teacher_a.hex])
            with self.assertRaises(CollaborationError) as caught:
                start_over(session, self._principal(self.teacher_a, "甲老师"),
                           request_id=request_id, verify_hash="q" * 64)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "GARDEN_LINKED")
        with self.Session() as session:
            self.assertIsNone(session.get(StartOverReceipt, str(request_id)))
            self.assertIsNotNone(session.get(Teacher, self.teacher_a))
            self.assertIsNone(session.get(TeacherToken, token_id).revoked_at)

        for bad in ({}, {self.teacher_a.hex: True}, 5, object()):
            request_id = uuid4()
            with self.Session() as session:
                session.info["garden_protected_teachers"] = bad
                with self.assertRaises(CollaborationError) as refused:
                    start_over(session,
                               self._principal(self.teacher_a, "甲老师"),
                               request_id=request_id,
                               verify_hash="q" * 64)
            self.assertEqual(refused.exception.code,
                             "GARDEN_PROTECT_INVALID")
            with self.Session() as session:
                self.assertIsNone(session.get(StartOverReceipt,
                                              str(request_id)))
                self.assertIsNotNone(session.get(Teacher, self.teacher_a))
                self.assertIsNone(
                    session.get(TeacherToken, token_id).revoked_at)

@unittest.skipUnless(
    _legacy_url(),
    "set KGM_COLLAB_TEST_DATABASE_URL to an isolated 0015-only database",
)
class Legacy0015WithoutExtensionTests(unittest.TestCase):
    """The frozen 0015 contract unchanged when garden_links is absent."""

    @classmethod
    def setUpClass(cls):
        url = _legacy_url()
        parsed = make_url(url)
        if parsed.drivername != "mysql+pymysql" or parsed.host not in ("127.0.0.1", "localhost"):
            raise AssertionError("isolated MySQL loopback required")
        cls.engine = create_engine(url, hide_parameters=True,
                                   isolation_level="READ COMMITTED")
        cls.addClassCleanup(cls.engine.dispose)
        cls.Session = sessionmaker(
            bind=cls.engine, autoflush=False, expire_on_commit=False)

    def test_legacy_reset_without_table_and_link_refused(self):
        from app.collaboration import garden_link
        school_id = uuid4()
        teacher_id = uuid4()
        with self.Session() as session:
            with session.begin():
                session.add(School(id=school_id, name="合成幼儿园"))
                session.flush()
                session.add(Teacher(id=teacher_id, school_id=school_id,
                                    display_name="旧合同老师"))
                session.flush()
        with self.Session() as session:
            with self.assertRaises(CollaborationError) as refused:
                garden_link.link_garden_teacher(
                    session, teacher_id=teacher_id, school_id=school_id,
                    site="S1", kindergarten="甲园", account="legacy-check")
        self.assertEqual(refused.exception.code, "GARDEN_LINKS_MISSING")
        principal = TeacherPrincipal(
            teacher_id=teacher_id, school_id=school_id,
            display_name="旧合同老师", school_name="合成幼儿园",
            token_id=uuid4())
        request_id = uuid4()
        with self.Session() as session:
            counts = start_over(session, principal, request_id=request_id,
                                verify_hash="u" * 64)
        self.assertIn("revoked_tokens", counts)
        with self.Session() as session:
            self.assertIsNone(session.get(Teacher, teacher_id))
            self.assertEqual(completed_receipt(
                session, request_id=request_id, verify_hash="u" * 64), counts)

    def test_protected_list_refuses_without_any_table(self):
        teacher_id = uuid4()
        school_id = uuid4()
        with self.Session() as session:
            with session.begin():
                session.add(School(id=school_id, name="合成幼儿园"))
                session.flush()
                session.add(Teacher(id=teacher_id, school_id=school_id,
                                    display_name="保护清单老师"))
                session.flush()
        principal = TeacherPrincipal(
            teacher_id=teacher_id, school_id=school_id,
            display_name="保护清单老师", school_name="合成幼儿园",
            token_id=uuid4())
        request_id = uuid4()
        with self.Session() as session:
            session.info["garden_protected_teachers"] = {teacher_id.hex}
            with self.assertRaises(CollaborationError) as caught:
                start_over(session, principal, request_id=request_id,
                           verify_hash="t" * 64)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "GARDEN_LINKED")
        with self.Session() as session:
            self.assertIsNone(session.get(StartOverReceipt, str(request_id)))
            self.assertIsNotNone(session.get(Teacher, teacher_id))
        with self.Session() as session:
            counts = start_over(session, principal, request_id=request_id,
                                verify_hash="t" * 64)
        self.assertIn("revoked_tokens", counts)
        with self.Session() as session:
            self.assertIsNone(session.get(Teacher, teacher_id))
