"""Bind actually applied library sections to each local daily content version.

Revision ID: 20261129_0024_local_daily_activity_sources
Revises: 20261126_0023_local_todo_nextcloud_sync
Create Date: 2026-11-29

Forward-only addition.  Existing plans, content versions, history, exports and
backups keep their identity and timestamps; a database created before this
feature simply has no source rows.  The remote garden activity library is not
an authority over local plans: this table records only which published
activity/version a teacher explicitly applied to a local section.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0024_local_daily_activity_sources"
down_revision: Union[str, None] = "20261126_0023_local_todo_nextcloud_sync"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_daily_plan_activity_sources",
        sa.Column("content_id", sa.String(length=32), nullable=False),
        sa.Column("section_code", sa.String(length=32), nullable=False),
        sa.Column("daily_plan_id", sa.String(length=32), nullable=False),
        sa.Column("content_version", sa.Integer(), nullable=False),
        sa.Column("activity_id", sa.String(length=64), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=False), nullable=False),
        sa.CheckConstraint(
            "section_code IN ('morning_games', 'morning_talk', "
            "'group_activity', 'post_group_games', 'afternoon_outdoor')",
            name="ck_local_daily_plan_activity_sources_section",
        ),
        sa.CheckConstraint(
            "length(activity_id) BETWEEN 1 AND 64",
            name="ck_local_daily_plan_activity_sources_activity_id",
        ),
        sa.CheckConstraint(
            "typeof(version_no) = 'integer' AND version_no >= 1",
            name="ck_local_daily_plan_activity_sources_version",
        ),
        sa.ForeignKeyConstraint(
            ["daily_plan_id", "content_id", "content_version"],
            [
                "local_daily_plan_contents.daily_plan_id",
                "local_daily_plan_contents.id",
                "local_daily_plan_contents.version",
            ],
            name="fk_local_daily_plan_activity_sources_content",
        ),
        sa.PrimaryKeyConstraint(
            "content_id",
            "section_code",
            name="pk_local_daily_plan_activity_sources",
        ),
    )
    op.create_index(
        "ix_local_daily_plan_activity_sources_plan_version",
        "local_daily_plan_activity_sources",
        ["daily_plan_id", "content_version"],
    )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
