"""Local archive lineage and monotonic effective-change sequence.

Forward-only additive migration: creates ``local_continuity_state`` and gives
an existing single local profile its independent random lineage with sequence
0.  Empty databases get no row until profile initialization creates one.  No
existing table, row, format-1 manifest field or communication contract is
changed.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261231_0031_local_continuity"
down_revision: Union[str, None] = "20261201_0030_local_weekly_domain"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_continuity_state",
        sa.Column("profile_id", sa.String(length=32), nullable=False),
        sa.Column("lineage_id", sa.String(length=64), nullable=False),
        sa.Column("change_seq", sa.Integer(), nullable=False),
        sa.Column(
            "last_change_at", sa.DateTime(timezone=False), nullable=True
        ),
        sa.Column("changed_modules_json", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=False), nullable=False
        ),
        sa.PrimaryKeyConstraint(
            "profile_id", name="pk_local_continuity_state"
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["local_profile.id"],
            name="fk_local_continuity_state_profile",
        ),
        sa.UniqueConstraint(
            "lineage_id", name="uq_local_continuity_state_lineage"
        ),
        sa.CheckConstraint(
            "length(lineage_id) BETWEEN 16 AND 64",
            name="ck_local_continuity_state_lineage",
        ),
        sa.CheckConstraint(
            "typeof(change_seq) = 'integer' AND change_seq >= 0",
            name="ck_local_continuity_state_seq",
        ),
    )
    bind = op.get_bind()
    timestamp = datetime.now(timezone.utc).replace(tzinfo=None).strftime(
        "%Y-%m-%d %H:%M:%S.%f"
    )
    profiles = bind.execute(sa.text("SELECT id FROM local_profile")).fetchall()
    for (profile_id,) in profiles:
        bind.execute(
            sa.text(
                "INSERT INTO local_continuity_state "
                "(profile_id, lineage_id, change_seq, last_change_at, "
                " changed_modules_json, created_at) "
                "VALUES (:profile_id, :lineage_id, 0, NULL, NULL, :created_at)"
            ),
            {
                "profile_id": profile_id,
                "lineage_id": uuid.uuid4().hex,
                "created_at": timestamp,
            },
        )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
