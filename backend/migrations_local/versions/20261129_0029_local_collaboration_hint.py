"""A non-secret record that this archive once linked to online collaboration.

The process-memory bearer is (correctly) never persisted.  Without *any* durable
hint, a teacher who used collaboration, closed the app and reopened it looks
exactly like a purely local archive — and a "reset my data" could then silently
leave her server-side data behind.  This table stores only the minimum needed to
recognise that situation: the local profile, and the service-side school/teacher
ids.  It holds no token, password, name or content, and it is removed by the
reset itself.

Revision ID: 20261129_0029_local_collaboration_hint
Revises: 20261129_0028_local_reset_pending
Create Date: 2026-11-30
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0029_local_collaboration_hint"
down_revision: Union[str, None] = "20261129_0028_local_reset_pending"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_collaboration_hint",
        sa.Column("profile_id", sa.String(length=32), primary_key=True),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("teacher_id", sa.String(length=36), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=False), nullable=False),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["local_profile.id"],
            name="fk_local_collaboration_hint_profile",
        ),
    )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
