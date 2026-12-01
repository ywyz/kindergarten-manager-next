"""MySQL 8.4 tables for the school activity library (园本活动库).

An activity belongs to one school and one author teacher.  Every published
revision is an immutable version row plus its projected section rows; the
activity row only carries the status and the current-version pointer.  Local
draft text, class/term/date context, photos, children data and AI dialogue
stay in the desktop SQLite profile and are never mirrored here.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.mysql import VARCHAR
from sqlalchemy.orm import Mapped, mapped_column

from .models import CollaborationBase, UTCDateTime


def _table_options() -> dict[str, str]:
    return {
        "mysql_engine": "InnoDB",
        "mysql_charset": "utf8mb4",
        "mysql_collate": "utf8mb4_0900_ai_ci",
    }


def _ascii_string(length: int) -> String:
    return String(length).with_variant(
        VARCHAR(length, charset="ascii", collation="ascii_bin"),
        "mysql",
    )


class LibraryActivity(CollaborationBase):
    __tablename__ = "library_activities"
    __table_args__ = (
        CheckConstraint(
            "status in ('published', 'withdrawn')",
            name="ck_library_activity_status",
        ),
        CheckConstraint(
            "current_version_no >= 1",
            name="ck_library_activity_version",
        ),
        CheckConstraint(
            "(status = 'withdrawn' and withdrawn_at is not null) "
            "or (status = 'published' and withdrawn_at is null)",
            name="ck_library_activity_withdrawn",
        ),
        CheckConstraint(
            "share_rev is null or share_rev >= 1",
            name="ck_library_share_rev",
        ),
        ForeignKeyConstraint(
            ["author_teacher_id", "school_id"],
            ["teachers.id", "teachers.school_id"],
            name="fk_library_activity_author_school",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["school_id"],
            ["schools.id"],
            name="fk_library_activity_school",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_library_activity_school_status",
            "school_id",
            "status",
            "updated_at",
        ),
        Index(
            "ix_library_activity_author_school",
            "author_teacher_id",
            "school_id",
        ),
        # One auto-shared plan has exactly one activity.  NULLs (historical rows
        # and ordinary manual publishes) are not constrained by MySQL UNIQUE.
        Index("uq_library_share_uid", "share_uid", unique=True),
        _table_options(),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    school_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
    )
    author_teacher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    # A teacher who reset her data detaches from content that stays shared: the
    # id is cleared and this retained label keeps the detail view readable.
    author_name_snapshot: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    status: Mapped[str] = mapped_column(_ascii_string(16), nullable=False)
    current_version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    # Idempotent daily-plan auto-share identity.  ``share_uid`` is derived on the
    # server from the authenticated teacher and the teacher's own plan id;
    # ``share_rev`` is the share revision (the local plan content version).
    # Both are NULL for manual publishes and for every row predating the slice.
    share_uid: Mapped[str | None] = mapped_column(_ascii_string(64), nullable=True)
    share_rev: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LibraryActivityVersion(CollaborationBase):
    __tablename__ = "library_activity_versions"
    __table_args__ = (
        CheckConstraint("version_no >= 1", name="ck_library_version_no"),
        CheckConstraint(
            "age_band in ('small', 'middle', 'large')",
            name="ck_library_version_age_band",
        ),
        CheckConstraint(
            "char_length(title) between 1 and 120",
            name="ck_library_version_title",
        ),
        CheckConstraint(
            "summary is null or char_length(summary) between 1 and 1000",
            name="ck_library_version_summary",
        ),
        ForeignKeyConstraint(
            ["activity_id"],
            ["library_activities.id"],
            name="fk_library_version_activity",
            ondelete="CASCADE",
        ),
        Index(
            "ix_library_version_age_band",
            "age_band",
            "published_at",
        ),
        _table_options(),
    )

    activity_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True
    )
    version_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    age_band: Mapped[str] = mapped_column(_ascii_string(8), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    tags_json: Mapped[list] = mapped_column(JSON, nullable=False)
    teaching_tip: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )


class LibraryActivitySection(CollaborationBase):
    __tablename__ = "library_activity_sections"
    __table_args__ = (
        CheckConstraint(
            "section_code in ("
            "'morning_games', 'morning_talk', 'group_activity', "
            "'post_group_games', 'afternoon_outdoor')",
            name="ck_library_section_code",
        ),
        CheckConstraint(
            "char_length(section_title) between 1 and 40",
            name="ck_library_section_title",
        ),
        CheckConstraint(
            "content_schema_version = 1",
            name="ck_library_section_schema",
        ),
        ForeignKeyConstraint(
            ["activity_id", "version_no"],
            [
                "library_activity_versions.activity_id",
                "library_activity_versions.version_no",
            ],
            name="fk_library_section_version",
            ondelete="CASCADE",
        ),
        Index("ix_library_section_code", "section_code"),
        _table_options(),
    )

    activity_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True
    )
    version_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    section_code: Mapped[str] = mapped_column(
        _ascii_string(32), primary_key=True
    )
    section_title: Mapped[str] = mapped_column(String(40), nullable=False)
    content_json: Mapped[dict | list] = mapped_column(JSON, nullable=False)
    content_schema_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    search_text: Mapped[str] = mapped_column(Text, nullable=False)
