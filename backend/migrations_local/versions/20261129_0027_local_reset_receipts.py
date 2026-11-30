"""Idempotent self-reset receipts that survive the profile they reset.

Revision ID: 20261129_0027_local_reset_receipts
Revises: 20261129_0026_local_desktop_preferences
Create Date: 2026-11-30

A reset deletes the teacher's profile, so a receipt that hung off the profile
could not survive it.  This table is deliberately profile-independent: it records
only the request id, the *generation* the reset was performed against, and a
count-only summary.  It never stores business text, a name, a key or a path.

Purpose: replaying the same ``request_id`` after a successful reset — even after
a restart, and even after a *new* profile has since been created — must be a
no-op that returns the original receipt.  It must never reset the new profile.
The stored generation is what makes that binding explicit: a replay whose
generation differs from the recorded one is refused rather than applied.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0027_local_reset_receipts"
down_revision: Union[str, None] = "20261129_0026_local_desktop_preferences"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_reset_receipts",
        sa.Column(
            "request_id", sa.String(length=36), nullable=False
        ),
        sa.Column(
            "generation_hash", sa.String(length=64), nullable=False
        ),
        sa.Column("summary_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=False), nullable=False),
        sa.CheckConstraint(
            "length(request_id) BETWEEN 1 AND 36",
            name="ck_local_reset_receipts_request_id",
        ),
        sa.CheckConstraint(
            "length(generation_hash) = 64",
            name="ck_local_reset_receipts_generation_hash",
        ),
        sa.PrimaryKeyConstraint(
            "request_id", name="pk_local_reset_receipts"
        ),
    )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
