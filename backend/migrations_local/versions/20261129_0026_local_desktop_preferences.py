"""Persist desktop UI preferences in the local archive database.

Revision ID: 20261129_0026_local_desktop_preferences
Revises: 20261129_0025_local_feedback_history
Create Date: 2026-11-29

Forward-only addition.  Existing archives simply have no row and receive the
documented defaults.  These values are application settings (first-run guide,
share choice, autosave/sync intervals and completed-todo visibility); keeping
them in SQLite makes them part of the same backup/restore contract as the rest
of the archive.  No credential, path or business content is stored here.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0026_local_desktop_preferences"
down_revision: Union[str, None] = "20261129_0025_local_feedback_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_desktop_preferences",
        sa.Column("profile_id", sa.String(length=32), nullable=False),
        sa.Column(
            "auto_save_minutes",
            sa.Integer(),
            nullable=False,
            server_default="5",
        ),
        sa.Column(
            "todo_sync_minutes",
            sa.Integer(),
            nullable=False,
            server_default="15",
        ),
        sa.Column(
            "first_run_guide_seen",
            sa.Boolean(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "daily_share_choice",
            sa.String(length=8),
            nullable=False,
            server_default="unset",
        ),
        sa.Column(
            "show_completed_todos",
            sa.Boolean(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("updated_at", sa.DateTime(timezone=False), nullable=False),
        sa.CheckConstraint(
            "typeof(auto_save_minutes) = 'integer' AND "
            "auto_save_minutes IN (0, 1, 5, 10, 15, 30)",
            name="ck_local_desktop_preferences_autosave",
        ),
        sa.CheckConstraint(
            "typeof(todo_sync_minutes) = 'integer' AND "
            "todo_sync_minutes IN (0, 5, 15, 30, 60)",
            name="ck_local_desktop_preferences_sync",
        ),
        sa.CheckConstraint(
            "first_run_guide_seen IN (0, 1)",
            name="ck_local_desktop_preferences_guide",
        ),
        sa.CheckConstraint(
            "daily_share_choice IN ('unset', 'enabled', 'disabled')",
            name="ck_local_desktop_preferences_share",
        ),
        sa.CheckConstraint(
            "show_completed_todos IN (0, 1)",
            name="ck_local_desktop_preferences_completed",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["local_profile.id"],
            name="fk_local_desktop_preferences_profile",
        ),
        sa.PrimaryKeyConstraint(
            "profile_id", name="pk_local_desktop_preferences"
        ),
    )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
