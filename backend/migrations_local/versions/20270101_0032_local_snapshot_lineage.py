"""Snapshot-specific direct-source declaration (technical, isolated copy only).

Forward-only additive migration: creates ``local_snapshot_source`` as an empty
technical table.  No existing table, row, format-1 manifest field or historical
incremental chain is changed.  Active archives carry no row; a new-style
snapshot binds its declaration only in its isolated database copy.  Old
archives therefore remain source-unknown, never a confirmed parentless root.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20270101_0032_snapshot_lineage"
down_revision: Union[str, None] = "20261231_0031_local_continuity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_snapshot_source",
        sa.Column("profile_id", sa.String(length=32), nullable=False),
        sa.Column("snapshot_id", sa.String(length=32), nullable=False),
        sa.Column("family_id", sa.String(length=64), nullable=False),
        sa.Column("change_seq", sa.Integer(), nullable=False),
        sa.Column("source_state", sa.String(length=16), nullable=False),
        sa.Column("parent_snapshot_id", sa.String(length=32), nullable=True),
        sa.Column("parent_package_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=False), nullable=False
        ),
        sa.PrimaryKeyConstraint(
            "profile_id", name="pk_local_snapshot_source"
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["local_profile.id"],
            name="fk_local_snapshot_source_profile",
        ),
        sa.CheckConstraint(
            "length(snapshot_id) = 32",
            name="ck_local_snapshot_source_snapshot",
        ),
        sa.CheckConstraint(
            "length(family_id) BETWEEN 16 AND 64",
            name="ck_local_snapshot_source_family",
        ),
        sa.CheckConstraint(
            "typeof(change_seq) = 'integer' AND change_seq >= 0",
            name="ck_local_snapshot_source_seq",
        ),
        sa.CheckConstraint(
            "source_state IN ('unknown', 'root', 'parent')",
            name="ck_local_snapshot_source_state",
        ),
        sa.CheckConstraint(
            "(source_state = 'parent' AND parent_snapshot_id IS NOT NULL "
            "AND parent_package_sha256 IS NOT NULL "
            "AND length(parent_snapshot_id) = 32 "
            "AND length(parent_package_sha256) = 64) "
            "OR (source_state IN ('unknown', 'root') "
            "AND parent_snapshot_id IS NULL "
            "AND parent_package_sha256 IS NULL)",
            name="ck_local_snapshot_source_parent",
        ),
        sa.CheckConstraint(
            "parent_snapshot_id IS NULL OR parent_snapshot_id <> snapshot_id",
            name="ck_local_snapshot_source_self",
        ),
    )


def downgrade() -> None:
    raise RuntimeError(
        "local schema is forward-only; restore a verified backup instead"
    )
