"""Local feedback history and its pre-send pending intent.

Revision ID: 20261129_0025_local_feedback_history
Revises: 20261129_0024_local_daily_activity_sources
Create Date: 2026-11-29

Forward-only addition.  Existing databases simply have no history rows.

The private per-submission receipt is minted and committed *before* the network
call, together with the exact frozen upstream body (``frozen_body``) and a
``delivery_state`` (``pending`` -> ``confirmed`` / ``result_unknown``).  A lost
response or a crash therefore never mints a second receipt: a retry or a
restart reuses the same request id, receipt and byte-identical body, so the
server replays the original submission and the teacher keeps the ability to
read her replies.  The table never stores a provider key, backup password or
any other credential.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0025_local_feedback_history"
down_revision: Union[str, None] = "20261129_0024_local_daily_activity_sources"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_feedback_history",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("receipt", sa.String(length=128), nullable=False),
        sa.Column("frozen_body", sa.Text(), nullable=True),
        sa.Column("diagnostics_json", sa.Text(), nullable=True),
        sa.Column(
            "delivery_state",
            sa.String(length=16),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("last_error", sa.String(length=80), nullable=True),
        sa.Column("server_submission_id", sa.String(length=64), nullable=True),
        sa.Column("received_at", sa.String(length=40), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("contact", sa.String(length=200), nullable=True),
        sa.Column("app_version", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=True),
        sa.Column("admin_reply", sa.Text(), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=False), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=False), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=False), nullable=False),
        sa.CheckConstraint(
            "length(request_id) = 36", name="ck_local_feedback_request_id"
        ),
        sa.CheckConstraint(
            "length(receipt) BETWEEN 20 AND 128",
            name="ck_local_feedback_receipt",
        ),
        sa.CheckConstraint(
            "length(content) BETWEEN 1 AND 4000",
            name="ck_local_feedback_content",
        ),
        sa.CheckConstraint(
            "contact IS NULL OR length(contact) BETWEEN 1 AND 200",
            name="ck_local_feedback_contact",
        ),
        sa.CheckConstraint(
            "status IS NULL OR status IN ('new', 'processing', 'resolved')",
            name="ck_local_feedback_status",
        ),
        sa.CheckConstraint(
            "admin_reply IS NULL OR length(admin_reply) BETWEEN 1 AND 4000",
            name="ck_local_feedback_admin_reply",
        ),
        sa.CheckConstraint(
            "delivery_state IN ('pending', 'confirmed', 'result_unknown')",
            name="ck_local_feedback_delivery_state",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_local_feedback_history"),
        sa.UniqueConstraint("request_id", name="uq_local_feedback_request_id"),
    )
    op.create_index(
        "ix_local_feedback_history_created",
        "local_feedback_history",
        ["created_at"],
    )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
