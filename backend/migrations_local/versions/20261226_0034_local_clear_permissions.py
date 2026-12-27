"""Local decisions only. No data removal, transfer, or completion state."""
from alembic import op

revision = "20261226_0034_local_clear_permissions"
down_revision = "20261226_0033_local_offline_materials"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE copy_clear_permission (
        target TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        decided_at INTEGER NOT NULL, PRIMARY KEY(target, request_id))""")


def downgrade():
    raise RuntimeError("Preserve copy permission history")
