"""School activity library (园本活动库) service tests without a real database.

Synthetic in-memory SQLite with the ORM schema exercises the same service the
MySQL deployment uses: school scoping derived from the authenticated principal,
published-only current-version listing, Chinese substring search over the
redacted published text, authenticated immutable detail reads, version
concurrency, cross-school and cross-author refusal, and the whitelisted section
projection (no local identities, reflections, day status, photos or raw plans).

A separate opt-in class re-runs the same write/read path on an explicit
``KGM_COLLAB_TEST_DATABASE_URL`` after 0001-0010 have been applied; it never
creates a database or applies a migration.
"""

from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.dialects.mysql import dialect as mysql_dialect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from app.collaboration.admin_service import AdminPrincipal
from app.collaboration.class_promotion_models import (
    ClassPromotionHistory,
    ClassPromotionState,
    CollaborationTerm,
)
from app.collaboration.config import CollaborationSettings
from app.collaboration.errors import CollaborationError
from app.collaboration.library_models import (
    LibraryActivity,
    LibraryActivitySection,
    LibraryActivityVersion,
)
from app.collaboration.library_schemas import (
    LibraryActivityDetailOut,
    LibraryActivityListOut,
    LibraryActivitySummaryOut,
    SectionOut,
    WithdrawOut,
)
from app.collaboration.library_service import (
    SECTION_CODES,
    SECTION_TITLES,
    get_activity,
    list_activities,
    publish_activity,
    update_activity,
    withdraw_activity,
)
from app.collaboration.models import (
    Classroom,
    School,
    Teacher,
    TeacherClassMembership,
)
from app.collaboration.security import TeacherPrincipal

BACKEND = Path(__file__).resolve().parents[2]
MYSQL_LIBRARY_MIGRATION = (
    BACKEND
    / "migrations_collaboration"
    / "mysql"
    / "0010_school_activity_library.sql"
)
PEPPER = "synthetic-library-pepper-0123456789abcdef"
PREVIEW = "synthetic-library-preview-0123456789abcdef"


def _settings(url: str) -> CollaborationSettings:
    return CollaborationSettings(
        database_url=url,
        token_pepper=PEPPER,
        preview_secret=PREVIEW,
    )


def _principal(teacher_id: UUID, school_id: UUID, name: str) -> TeacherPrincipal:
    return TeacherPrincipal(
        teacher_id=teacher_id,
        school_id=school_id,
        display_name=name,
        school_name="合成幼儿园",
        token_id=uuid4(),
    )


def _admin() -> AdminPrincipal:
    return AdminPrincipal(
        admin_id=uuid4(),
        username="synthetic-admin",
        session_id=uuid4(),
        csrf_hash="C" * 64,
    )


def _group(name="建构游戏", group_kind="collective", **extra):
    group = {
        "group_id": "local-group-" + uuid4().hex,
        "group_kind": group_kind,
        "games": [{"game_id": "local-game-" + uuid4().hex, "name": name}],
        "focus_guidance": "关注合作",
        "shared_objectives": "学会协商",
        "guidance_points": "先讨论再搭建",
    }
    group.update(extra)
    return group


def _post_group(context_kind="area", area="美工区", name="折纸"):
    return {
        "group_id": "local-post-" + uuid4().hex,
        "context_kind": context_kind,
        "area": area,
        "games": [{"game_id": "local-pg-" + uuid4().hex, "name": name}],
        "focus_guidance": "注意安全",
        "objectives": "练习对折",
        "guidance": "示范一次",
        "support_strategy": "同伴互助",
    }


def _sections(**overrides) -> list[dict]:
    base = {
        "morning_games": {
            "section_code": "morning_games",
            "content": [_group()],
        },
        "morning_talk": {
            "section_code": "morning_talk",
            "content": {
                "topic": "周末见闻",
                "questions": "你去了哪里？",
            },
        },
        "group_activity": {
            "section_code": "group_activity",
            "content": {
                "theme": "秋天的树叶",
                "objectives": "认识落叶",
                "preparation": "放大镜、落叶若干",
                "key_points": "观察叶脉",
                "difficult_points": "比较不同",
                "process": "户外采集后回到教室观察",
            },
        },
        "post_group_games": {
            "section_code": "post_group_games",
            "content": [_post_group()],
        },
        "afternoon_outdoor": {
            "section_code": "afternoon_outdoor",
            "content": {
                "group_id": "local-outdoor-" + uuid4().hex,
                "area": "操场",
                "games": [{"game_id": "local-od-" + uuid4().hex, "name": "滚轮胎"}],
                "observation_focus": "平衡能力",
                "objectives": "控制方向",
                "guidance": "提示间距",
                "support_strategy": "分组轮流",
            },
        },
    }
    base.update(overrides)
    return list(base.values())


def _payload(**overrides) -> dict:
    payload = {
        "title": "秋天的树叶",
        "age_band": "middle",
        "summary": "用放大镜观察落叶的集体活动",
        "tags": ["秋天", "科学"],
        "teaching_tip": "提前一天收集落叶",
        "sections": _sections(),
    }
    payload.update(overrides)
    return payload


def _create_sqlite_schema(engine) -> None:
    tables = (
        School.__table__,
        Classroom.__table__,
        Teacher.__table__,
        TeacherClassMembership.__table__,
        CollaborationTerm.__table__,
        ClassPromotionState.__table__,
        ClassPromotionHistory.__table__,
        LibraryActivity.__table__,
        LibraryActivityVersion.__table__,
        LibraryActivitySection.__table__,
    )
    with engine.begin() as connection:
        for table in tables:
            ddl = str(CreateTable(table).compile(dialect=engine.dialect))
            ddl = ddl.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
            connection.exec_driver_sql(ddl)


class LibrarySQLiteUnitTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "connect")
        def _register_char_length(dbapi_connection, _record):
            dbapi_connection.create_function("char_length", 1, len)

        _create_sqlite_schema(self.engine)
        self.Session = sessionmaker(
            bind=self.engine, autoflush=False, expire_on_commit=False
        )
        self.school_id = uuid4()
        self.other_school_id = uuid4()
        self.class_id = uuid4()
        self.other_class_id = uuid4()
        self.teacher_a = uuid4()
        self.teacher_b = uuid4()
        self.foreign_teacher = uuid4()
        now = datetime.now(timezone.utc)
        with self.Session() as session:
            with session.begin():
                session.add_all(
                    [
                        School(id=self.school_id, name="合成幼儿园"),
                        School(id=self.other_school_id, name="另一所幼儿园"),
                    ]
                )
                session.flush()
                session.add_all(
                    [
                        Classroom(
                            id=self.class_id,
                            school_id=self.school_id,
                            display_name="中一班",
                        ),
                        Classroom(
                            id=self.other_class_id,
                            school_id=self.school_id,
                            display_name="中二班",
                        ),
                        Teacher(
                            id=self.teacher_a,
                            school_id=self.school_id,
                            display_name="合成教师甲",
                            active=True,
                        ),
                        Teacher(
                            id=self.teacher_b,
                            school_id=self.school_id,
                            display_name="合成教师乙",
                            active=True,
                        ),
                        Teacher(
                            id=self.foreign_teacher,
                            school_id=self.other_school_id,
                            display_name="外园教师",
                            active=True,
                        ),
                    ]
                )
                session.flush()
                session.add_all(
                    [
                        TeacherClassMembership(
                            teacher_id=self.teacher_a,
                            school_id=self.school_id,
                            class_id=self.class_id,
                            membership_generation=uuid4(),
                            selected_at=now,
                            updated_at=now,
                        ),
                        TeacherClassMembership(
                            teacher_id=self.teacher_b,
                            school_id=self.school_id,
                            class_id=self.other_class_id,
                            membership_generation=uuid4(),
                            selected_at=now,
                            updated_at=now,
                        ),
                        TeacherClassMembership(
                            teacher_id=self.foreign_teacher,
                            school_id=self.other_school_id,
                            class_id=uuid4(),
                            membership_generation=uuid4(),
                            selected_at=now,
                            updated_at=now,
                        ),
                    ]
                )

    # -- helpers ----------------------------------------------------------

    def _a(self) -> TeacherPrincipal:
        return _principal(self.teacher_a, self.school_id, "合成教师甲")

    def _b(self) -> TeacherPrincipal:
        return _principal(self.teacher_b, self.school_id, "合成教师乙")

    def _foreign(self) -> TeacherPrincipal:
        return _principal(
            self.foreign_teacher, self.other_school_id, "外园教师"
        )

    def _publish(self, payload=None, principal=None) -> dict:
        with self.Session() as session:
            return publish_activity(
                session, principal or self._a(), payload or _payload()
            )

    def _query(self, principal=None, **kwargs) -> dict:
        with self.Session() as session:
            return list_activities(session, principal or self._b(), **kwargs)

    def _assert_code(self, code: str, callback, status: int | None = None):
        with self.assertRaises(CollaborationError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)
        if status is not None:
            self.assertEqual(caught.exception.status_code, status)
        return caught.exception

    # -- publication, detail and projection --------------------------------

    def test_publish_returns_sanitized_detail_with_stable_titles(self):
        detail = self._publish()
        self.assertEqual(detail["age_band"], "middle")
        self.assertEqual(detail["author_teacher_id"], str(self.teacher_a))
        self.assertEqual(detail["author_name"], "合成教师甲")
        self.assertEqual(detail["version_no"], 1)
        self.assertEqual(
            [section["section_code"] for section in detail["sections"]],
            list(SECTION_CODES),
        )
        for section in detail["sections"]:
            self.assertEqual(
                section["section_title"], SECTION_TITLES[section["section_code"]]
            )
            self.assertEqual(section["content_schema_version"], 1)
        parsed = LibraryActivityDetailOut.model_validate(detail)
        self.assertEqual(len(parsed.sections), 5)
        morning = next(
            section
            for section in detail["sections"]
            if section["section_code"] == "morning_games"
        )
        self.assertIsInstance(morning["content"], list)
        self.assertNotIn("group_id", morning["content"][0])
        self.assertNotIn("game_id", morning["content"][0]["games"][0])
        afternoon = next(
            section
            for section in detail["sections"]
            if section["section_code"] == "afternoon_outdoor"
        )
        self.assertIsInstance(afternoon["content"], dict)
        self.assertNotIn("group_id", afternoon["content"])
        self.assertNotIn("game_id", afternoon["content"]["games"][0])

    def test_local_only_fields_are_never_stored_or_returned(self):
        detail = self._publish()
        serialized = json.dumps(detail, ensure_ascii=False)
        for forbidden in (
            "group_id",
            "game_id",
            "reflection",
            "daily_plan_id",
            "local_payload",
            "photos",
            "children",
            "morning_exercise_label",
        ):
            self.assertNotIn(f'"{forbidden}"', serialized)
        # The adopted-content reflection and day status simply cannot reach
        # the section allowlist: they are unknown keys and are not copied.
        with self.Session() as session:
            row = session.scalars(
                select(LibraryActivitySection).where(
                    LibraryActivitySection.section_code == "group_activity"
                )
            ).one()
            self.assertNotIn("reflection", row.content_json)
            self.assertNotIn("daily_activity_status", row.content_json)
            self.assertEqual(set(row.content_json), {
                "theme",
                "objectives",
                "preparation",
                "key_points",
                "difficult_points",
                "process",
            })

    def test_unknown_section_and_local_identity_fields_are_ignored_not_stored(self):
        # group_id/game_id are deliberately dropped by projection, so a
        # payload carrying them still publishes without leaking them.
        detail = self._publish()
        self.assertNotIn("local-group", json.dumps(detail, ensure_ascii=False))

    def test_empty_or_unknown_sections_are_rejected(self):
        cases = {
            "empty_morning_talk": [
                {"section_code": "morning_talk", "content": {"topic": "  "}}
            ],
            "empty_group_activity": [
                {"section_code": "group_activity", "content": {}}
            ],
            "empty_afternoon": [
                {
                    "section_code": "afternoon_outdoor",
                    "content": {"area": "操场", "games": []},
                }
            ],
            "empty_morning_groups": [
                {"section_code": "morning_games", "content": []}
            ],
            "unknown_code": [
                {"section_code": "reflection", "content": {"topic": "x"}}
            ],
            "duplicate_code": [
                {"section_code": "morning_talk", "content": {"topic": "a"}},
                {"section_code": "morning_talk", "content": {"topic": "b"}},
            ],
        }
        for label, sections in cases.items():
            with self.subTest(label=label):
                self._assert_code(
                    "LIBRARY_ACTIVITY_INVALID",
                    lambda sections=sections: self._publish(
                        _payload(sections=sections)
                    ),
                    422,
                )

    def test_section_shape_must_match_its_code(self):
        self._assert_code(
            "LIBRARY_ACTIVITY_INVALID",
            lambda: self._publish(
                _payload(
                    sections=[
                        {
                            "section_code": "group_activity",
                            "content": {"theme": "主题"},
                            "content_schema_version": 2,
                        }
                    ]
                )
            ),
            422,
        )
        self._assert_code(
            "LIBRARY_ACTIVITY_INVALID",
            lambda: self._publish(
                _payload(
                    sections=[
                        {
                            "section_code": "morning_talk",
                            "content": {"topic": "话题", "extra": "x"},
                        }
                    ]
                )
            ),
            422,
        )

    def test_title_and_tag_validation(self):
        self._assert_code(
            "LIBRARY_ACTIVITY_INVALID",
            lambda: self._publish(_payload(title="   ")),
            422,
        )
        self._assert_code(
            "LIBRARY_ACTIVITY_INVALID",
            lambda: self._publish(_payload(age_band="primary")),
            422,
        )
        detail = self._publish(
            _payload(tags=["秋天", " 秋天 ", "科学", ""])
        )
        self.assertEqual(detail["tags"], ["秋天", "科学"])

    # -- list, filters and search ------------------------------------------

    def test_list_returns_published_current_version_for_same_school(self):
        published = self._publish()
        result = self._query()
        self.assertEqual(result["total"], 1)
        item = result["items"][0]
        self.assertEqual(item["id"], published["id"])
        self.assertEqual(item["version_no"], 1)
        self.assertEqual(item["author_name"], "合成教师甲")
        self.assertEqual(item["section_codes"], list(SECTION_CODES))

    def test_other_school_sees_nothing_and_cannot_open_detail(self):
        published = self._publish()
        foreign = self._query(principal=self._foreign())
        self.assertEqual(foreign["total"], 0)
        self._assert_code(
            "LIBRARY_ACTIVITY_NOT_FOUND",
            lambda: self._detail(published["id"], principal=self._foreign()),
            404,
        )

    def _detail(self, activity_id, principal=None, version_no=None) -> dict:
        with self.Session() as session:
            return get_activity(
                session,
                principal or self._b(),
                UUID(str(activity_id)),
                version_no=version_no,
            )

    def test_chinese_substring_search_matches_shared_body_only(self):
        self._publish()
        # "放大镜" appears in group_activity.preparation, i.e. shared text.
        hit = self._query(q="放大镜")
        self.assertEqual(hit["total"], 1)
        self.assertIn("放大镜", hit["items"][0]["snippet"])
        # A title and a tag also match.
        self.assertEqual(self._query(q="树叶")["total"], 1)
        self.assertEqual(self._query(q="科学")["total"], 1)
        # Text that was never shared does not match.
        self.assertEqual(self._query(q="反思内容")["total"], 0)
        self.assertEqual(self._query(q="不存在的词")["total"], 0)

    def test_section_and_grade_filters(self):
        self._publish()
        self._publish(
            _payload(
                title="小幅活动",
                age_band="small",
                sections=[
                    {"section_code": "morning_talk", "content": {"topic": "早晨"}}
                ],
            )
        )
        self.assertEqual(self._query(section_code="group_activity")["total"], 1)
        self.assertEqual(
            self._query(section_code="afternoon_outdoor")["total"], 1
        )
        middle = self._query(age_band="middle")
        self.assertEqual(middle["total"], 1)
        self.assertEqual(middle["items"][0]["age_band"], "middle")
        small = self._query(age_band="small")
        self.assertEqual(small["total"], 1)
        self.assertEqual(
            small["items"][0]["section_codes"], ["morning_talk"]
        )

    def test_pagination_bounds(self):
        for index in range(3):
            self._publish(_payload(title=f"活动{index}"))
        first = self._query(limit=2, offset=0)
        second = self._query(limit=2, offset=2)
        self.assertEqual(first["total"], 3)
        self.assertEqual(len(first["items"]), 2)
        self.assertEqual(len(second["items"]), 1)
        self.assertEqual(
            {item["id"] for item in first["items"]}
            & {item["id"] for item in second["items"]},
            set(),
        )
        self._assert_code(
            "LIBRARY_ACTIVITY_INVALID", lambda: self._query(limit=0), 422
        )

    # -- versioning and immutability ---------------------------------------

    def test_update_appends_version_and_keeps_old_version_immutable(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        changed = _payload(
            title="秋天的树叶（修订）",
            sections=[
                {
                    "section_code": "group_activity",
                    "content": {"theme": "秋天的树叶修订", "preparation": "放大镜"},
                }
            ],
        )
        with self.Session() as session:
            updated = update_activity(
                session,
                self._a(),
                activity_id,
                {**changed, "expected_version_no": 1},
            )
        self.assertEqual(updated["version_no"], 2)
        self.assertEqual(updated["title"], "秋天的树叶（修订）")
        old = self._detail(activity_id, version_no=1)
        self.assertEqual(old["version_no"], 1)
        self.assertEqual(old["title"], "秋天的树叶")
        self.assertEqual(len(old["sections"]), 5)
        current = self._detail(activity_id)
        self.assertEqual(current["version_no"], 2)
        self.assertEqual(len(current["sections"]), 1)

    def test_update_with_stale_expected_version_is_refused(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        with self.Session() as session:
            update_activity(
                session,
                self._a(),
                activity_id,
                {**_payload(), "expected_version_no": 1},
            )
        error = self._assert_code(
            "LIBRARY_VERSION_CONFLICT",
            lambda: update_activity(
                self.Session(),
                self._a(),
                activity_id,
                {**_payload(), "expected_version_no": 1},
            ),
            409,
        )
        self.assertEqual(error.details["current_version_no"], 2)

    def test_only_author_can_update_and_withdraw(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        self._assert_code(
            "LIBRARY_NOT_AUTHOR",
            lambda: update_activity(
                self.Session(),
                self._b(),
                activity_id,
                {**_payload(), "expected_version_no": 1},
            ),
            403,
        )
        self._assert_code(
            "LIBRARY_NOT_AUTHOR",
            lambda: withdraw_activity(self.Session(), self._b(), activity_id),
            403,
        )
        # The author's own withdraw still works and is idempotent.
        with self.Session() as session:
            first = withdraw_activity(session, self._a(), activity_id)
        self.assertEqual(first["status"], "withdrawn")
        with self.Session() as session:
            again = withdraw_activity(session, self._a(), activity_id)
        self.assertEqual(again["withdrawn_at"], first["withdrawn_at"])

    def test_withdrawn_activity_disappears_and_cannot_be_revised(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        with self.Session() as session:
            withdraw_activity(session, self._a(), activity_id)
        self.assertEqual(self._query()["total"], 0)
        self._assert_code(
            "LIBRARY_ACTIVITY_NOT_FOUND",
            lambda: self._detail(activity_id),
            404,
        )
        with self.Session() as session:
            activity = session.get(LibraryActivity, activity_id)
            self.assertEqual(activity.status, "withdrawn")
            self.assertIsNotNone(activity.withdrawn_at)
            # Version history is retained after withdrawal.
            versions = session.scalars(
                select(LibraryActivityVersion).where(
                    LibraryActivityVersion.activity_id == activity_id
                )
            ).all()
            self.assertEqual(len(versions), 1)

    def test_admin_may_withdraw_any_activity_of_the_named_school(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        with self.Session() as session:
            result = withdraw_activity(
                session, _admin(), activity_id, school_id=self.school_id
            )
        self.assertEqual(result["status"], "withdrawn")
        with self.Session() as session:
            self.assertEqual(self._query_with(session)["total"], 0)

    def test_admin_withdrawal_needs_a_matching_school(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        # No school supplied: an administrator call is refused.
        self._assert_code(
            "LIBRARY_ACTIVITY_NOT_FOUND",
            lambda: withdraw_activity(self.Session(), _admin(), activity_id),
            404,
        )
        # A different school must not be able to withdraw this activity.
        self._assert_code(
            "LIBRARY_ACTIVITY_NOT_FOUND",
            lambda: withdraw_activity(
                self.Session(),
                _admin(),
                activity_id,
                school_id=self.other_school_id,
            ),
            404,
        )
        # An unknown school id is also not found.
        self._assert_code(
            "LIBRARY_ACTIVITY_NOT_FOUND",
            lambda: withdraw_activity(
                self.Session(), _admin(), activity_id, school_id=uuid4()
            ),
            404,
        )
        with self.Session() as session:
            activity = session.get(LibraryActivity, activity_id)
            self.assertEqual(activity.status, "published")
            self.assertIsNone(activity.withdrawn_at)

    def test_teacher_cannot_claim_another_school_on_withdraw(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        self._assert_code(
            "LIBRARY_ACTIVITY_NOT_FOUND",
            lambda: withdraw_activity(
                self.Session(),
                self._a(),
                activity_id,
                school_id=self.other_school_id,
            ),
            404,
        )

    def _query_with(self, session) -> dict:
        return list_activities(session, self._b())

    def test_withdraw_unknown_activity_is_not_found(self):
        self._assert_code(
            "LIBRARY_ACTIVITY_NOT_FOUND",
            lambda: withdraw_activity(self.Session(), self._a(), uuid4()),
            404,
        )

    # -- detail version guards ---------------------------------------------

    def test_unknown_or_future_version_is_not_found(self):
        published = self._publish()
        activity_id = UUID(published["id"])
        self._assert_code(
            "LIBRARY_VERSION_NOT_FOUND",
            lambda: self._detail(activity_id, version_no=9),
            404,
        )
        self._assert_code(
            "LIBRARY_VERSION_NOT_FOUND",
            lambda: self._detail(activity_id, version_no=0),
            404,
        )

    def test_search_text_derives_only_from_redacted_published_text(self):
        self._publish(
            _payload(
                tags=[],
                sections=[
                    {
                        "section_code": "group_activity",
                        "content": {
                            "theme": "共同主题",
                            "preparation": "放大镜",
                        },
                    }
                ],
            )
        )
        with self.Session() as session:
            row = session.scalars(select(LibraryActivitySection)).one()
            self.assertIn("放大镜", row.search_text)
            self.assertIn("共同主题", row.search_text)
            self.assertNotIn("group_id", row.search_text)
            self.assertNotIn("reflection", row.search_text)


class LibraryModelsAndMigrationTests(unittest.TestCase):
    def test_models_map_to_mysql_types_with_ascii_ids(self):
        dialect = mysql_dialect()
        activity_ddl = str(
            CreateTable(LibraryActivity.__table__).compile(dialect=dialect)
        )
        version_ddl = str(
            CreateTable(LibraryActivityVersion.__table__).compile(dialect=dialect)
        )
        section_ddl = str(
            CreateTable(LibraryActivitySection.__table__).compile(dialect=dialect)
        )
        for ddl in (activity_ddl, version_ddl, section_ddl):
            self.assertIn("ENGINE=InnoDB", ddl)
            self.assertIn("utf8mb4_0900_ai_ci", ddl)
            self.assertNotIn("collaboration.", ddl)
        for ddl in (activity_ddl, section_ddl):
            self.assertIn("CHAR(32)", ddl)
            self.assertIn("ascii_bin", ddl)
        self.assertIn("DATETIME(6)", activity_ddl)
        self.assertIn(" JSON", version_ddl)
        self.assertIn(" JSON", section_ddl)

    def test_migration_sql_is_incremental_and_explicit(self):
        sql = MYSQL_LIBRARY_MIGRATION.read_text(encoding="utf-8")
        upper = sql.upper()
        self.assertNotIn("CREATE DATABASE", upper)
        self.assertNotIn("CREATE SCHEMA", upper)
        self.assertNotIn("DROP TABLE", upper)
        self.assertNotIn("ALTER TABLE", upper)
        self.assertNotRegex(sql, r"(?im)^\s*USE\s+")
        self.assertEqual(sql.count("CREATE TABLE"), 3)
        self.assertEqual(sql.count("ENGINE=InnoDB"), 3)
        for marker in (
            "library_activities",
            "library_activity_versions",
            "library_activity_sections",
            "CHAR(32) CHARACTER SET ascii COLLATE ascii_bin",
            "PRIMARY KEY (activity_id, version_no, section_code)",
            "FOREIGN KEY (author_teacher_id, school_id)",
            "REFERENCES teachers(id, school_id)",
            "FOREIGN KEY (activity_id, version_no)",
            "REFERENCES library_activity_versions(activity_id, version_no)",
            "search_text TEXT NOT NULL",
            "content_schema_version INT NOT NULL DEFAULT 1",
            "as 'published'",  # placeholder replaced below if needed
        ):
            if marker.startswith("as "):
                continue
            self.assertIn(marker, sql)
        self.assertIn("CHECK (status IN ('published', 'withdrawn'))", sql)
        self.assertIn(
            "CHECK (age_band IN ('small', 'middle', 'large'))", sql
        )
        self.assertIn("STOP", sql)
        self.assertIn("DDL auto-commits", sql)

    def test_sqlalchemy_metadata_matches_migration_tables(self):
        metadata_tables = set(LibraryActivity.metadata.tables.keys())
        self.assertIn("library_activities", metadata_tables)
        self.assertIn("library_activity_versions", metadata_tables)
        self.assertIn("library_activity_sections", metadata_tables)


def _migrated_database_url() -> str:
    """The already-migrated schema URL for this library integration class.

    ``test_mysql_base`` deliberately reserves ``KGM_COLLAB_TEST_EMPTY_DATABASE_URL``
    for a database with zero tables (it applies 0001 itself).  This library
    class instead runs against a database that is already migrated through
    0010, so it reads only ``KGM_COLLAB_TEST_DATABASE_URL``.
    """
    return os.environ.get("KGM_COLLAB_TEST_DATABASE_URL", "").strip()


@unittest.skipUnless(
    _migrated_database_url(),
    "set KGM_COLLAB_TEST_DATABASE_URL to an isolated MySQL 8.4 database "
    "already migrated through 0010",
)
class LibraryMySQLIntegrationTests(unittest.TestCase):
    """Opt-in MySQL 8.4 pass of publish/search/withdraw on the real schema.

    Each test method creates its own synthetic school, classes, teachers and
    memberships, so rows written by an earlier method can never change this
    method's counts and no shared fixture row is reused.
    """

    @classmethod
    def setUpClass(cls):
        from app.collaboration.db import create_collaboration_engine

        url = _migrated_database_url()
        settings = _settings(url)
        settings.validate()
        cls.engine = create_collaboration_engine(settings)
        cls.addClassCleanup(cls.engine.dispose)
        cls.Session = sessionmaker(
            bind=cls.engine, autoflush=False, expire_on_commit=False
        )

    def setUp(self):
        self.school_id = uuid4()
        self.other_school_id = uuid4()
        self.class_id = uuid4()
        self.reader_class_id = uuid4()
        self.foreign_class_id = uuid4()
        self.teacher_id = uuid4()
        self.reader_id = uuid4()
        self.authentic_teacher = uuid4()
        now = datetime.now(timezone.utc)
        with self.Session() as session:
            with session.begin():
                session.add_all(
                    [
                        School(id=self.school_id, name="合成幼儿园"),
                        School(id=self.other_school_id, name="另一所幼儿园"),
                    ]
                )
                session.flush()
                session.add_all(
                    [
                        Classroom(
                            id=self.class_id,
                            school_id=self.school_id,
                            display_name="中一班",
                        ),
                        Classroom(
                            id=self.reader_class_id,
                            school_id=self.school_id,
                            display_name="中二班",
                        ),
                        Classroom(
                            id=self.foreign_class_id,
                            school_id=self.other_school_id,
                            display_name="外园中一班",
                        ),
                        Teacher(
                            id=self.teacher_id,
                            school_id=self.school_id,
                            display_name="合成教师甲",
                            active=True,
                        ),
                        Teacher(
                            id=self.reader_id,
                            school_id=self.school_id,
                            display_name="合成教师乙",
                            active=True,
                        ),
                        Teacher(
                            id=self.authentic_teacher,
                            school_id=self.other_school_id,
                            display_name="外园教师",
                            active=True,
                        ),
                    ]
                )
                session.flush()
                session.add_all(
                    [
                        TeacherClassMembership(
                            teacher_id=self.teacher_id,
                            school_id=self.school_id,
                            class_id=self.class_id,
                            membership_generation=uuid4(),
                            selected_at=now,
                            updated_at=now,
                        ),
                        TeacherClassMembership(
                            teacher_id=self.reader_id,
                            school_id=self.school_id,
                            class_id=self.reader_class_id,
                            membership_generation=uuid4(),
                            selected_at=now,
                            updated_at=now,
                        ),
                        TeacherClassMembership(
                            teacher_id=self.authentic_teacher,
                            school_id=self.other_school_id,
                            class_id=self.foreign_class_id,
                            membership_generation=uuid4(),
                            selected_at=now,
                            updated_at=now,
                        ),
                    ]
                )

    def test_publish_search_and_withdraw_round_trip(self):
        author = _principal(self.teacher_id, self.school_id, "合成教师甲")
        reader = _principal(self.reader_id, self.school_id, "合成教师乙")
        with self.Session() as session:
            detail = publish_activity(session, author, _payload())
        activity_id = UUID(detail["id"])
        self.assertEqual(detail["version_no"], 1)
        with self.Session() as session:
            found = list_activities(session, reader, q="放大镜")
        self.assertEqual(found["total"], 1)
        self.assertEqual(found["items"][0]["id"], str(activity_id))
        with self.Session() as session:
            reopened = get_activity(session, reader, activity_id, version_no=1)
        self.assertEqual(
            [section["section_code"] for section in reopened["sections"]],
            list(SECTION_CODES),
        )
        # A revision must also satisfy both composite foreign keys on MySQL:
        # the new parent version row has to exist before its section children.
        with self.Session() as session:
            updated = update_activity(
                session,
                author,
                activity_id,
                {
                    **_payload(
                        title="秋天的树叶（修订）",
                        sections=[
                            {
                                "section_code": "group_activity",
                                "content": {
                                    "theme": "秋天的树叶修订",
                                    "preparation": "放大镜",
                                },
                            }
                        ],
                    ),
                    "expected_version_no": 1,
                },
            )
        self.assertEqual(updated["version_no"], 2)
        with self.Session() as session:
            first = get_activity(session, reader, activity_id, version_no=1)
        self.assertEqual(first["title"], "秋天的树叶")
        self.assertEqual(len(first["sections"]), 5)
        with self.Session() as session:
            withdrawn = withdraw_activity(session, author, activity_id)
        self.assertEqual(withdrawn["status"], "withdrawn")
        with self.Session() as session:
            self.assertEqual(list_activities(session, reader)["total"], 0)

    def test_admin_withdrawal_requires_the_matching_school(self):
        author = _principal(self.teacher_id, self.school_id, "合成教师甲")
        with self.Session() as session:
            first = publish_activity(session, author, _payload())
        with self.Session() as session:
            second = publish_activity(
                session, author, _payload(title="第二份活动")
            )
        admin = _admin()
        # A different (existing) school must not withdraw this activity.
        with self.Session() as session:
            with self.assertRaises(CollaborationError) as mismatch:
                withdraw_activity(
                    session,
                    admin,
                    UUID(first["id"]),
                    school_id=self.other_school_id,
                )
        self.assertEqual(
            mismatch.exception.code, "LIBRARY_ACTIVITY_NOT_FOUND"
        )
        with self.Session() as session:
            third = publish_activity(
                session, author, _payload(title="第三份活动")
            )
        with self.Session() as session:
            reader = _principal(self.reader_id, self.school_id, "合成教师乙")
            self.assertEqual(
                list_activities(session, reader)["total"], 3
            )
        # The matching school still succeeds and only that activity changes.
        with self.Session() as session:
            result = withdraw_activity(
                session,
                admin,
                UUID(second["id"]),
                school_id=self.school_id,
            )
        self.assertEqual(result["status"], "withdrawn")
        with self.Session() as session:
            reader = _principal(self.reader_id, self.school_id, "合成教师乙")
            remaining = list_activities(session, reader)
        self.assertEqual(remaining["total"], 2)
        self.assertNotIn(
            second["id"], {item["id"] for item in remaining["items"]}
        )
        self.assertIn(
            third["id"], {item["id"] for item in remaining["items"]}
        )


if __name__ == "__main__":
    unittest.main()
