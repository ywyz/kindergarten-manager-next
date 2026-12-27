"""P2.6 immutable protected versions and their manual delivery journal."""
from alembic import op

revision = "20261226_0031_local_pending_delivery"
down_revision = "20261201_0030_local_weekly_domain"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE protected_daily_version (
        scope TEXT NOT NULL, local_version INTEGER NOT NULL, body TEXT NOT NULL,
        content_fp TEXT NOT NULL, baseline INTEGER NOT NULL, previous_op TEXT,
        op_no TEXT PRIMARY KEY, UNIQUE(scope,local_version))""")
    op.execute("""CREATE TABLE protected_delivery (
        op_no TEXT PRIMARY KEY REFERENCES protected_daily_version(op_no),
        status TEXT NOT NULL CHECK(status IN
          ('pending','unknown','conflict','failed','confirmed')),
        result_version INTEGER, remote_body TEXT, remote_version INTEGER)""")


def downgrade():
    raise RuntimeError("Preserve protected versions and receipts")
