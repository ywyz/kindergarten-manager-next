"""A single pending self-reset, persisted before the first network call.

The reset has two remote legs (the collaboration start-over and the per-receipt
feedback delete).  Either may be temporarily unreachable; if the local machine
forgot the values it minted, a retry would create a *new* verification token and
could never read the completion receipt of the earlier attempt — and a restart
would lose it entirely.

This table records, before anything leaves the machine, the request id, the
single-purpose verify token and the archive generation the reset belongs to.  A
retry (same request id or after a restart) reuses the stored token, so the
completion receipt stays readable.  The row holds no personal content and is
removed as part of the reset itself.

Revision ID: 20261129_0028_local_reset_pending
Revises: 20261129_0027_local_reset_receipts
Create Date: 2026-11-30
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0028_local_reset_pending"
down_revision: Union[str, None] = "20261129_0027_local_reset_receipts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_reset_pending",
        # One row only: a teacher can have at most one reset in flight.
        sa.Column("singleton", sa.Integer(), primary_key=True),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("verify_token", sa.String(length=128), nullable=False),
        sa.Column("generation_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=False), nullable=False),
        sa.CheckConstraint(
            "singleton = 1", name="ck_local_reset_pending_singleton"
        ),
        sa.CheckConstraint(
            "length(request_id) = 36", name="ck_local_reset_pending_request_id"
        ),
        sa.CheckConstraint(
            "length(verify_token) BETWEEN 20 AND 128",
            name="ck_local_reset_pending_verify_token",
        ),
        sa.CheckConstraint(
            "length(generation_hash) = 64",
            name="ck_local_reset_pending_generation_hash",
        ),
    )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
