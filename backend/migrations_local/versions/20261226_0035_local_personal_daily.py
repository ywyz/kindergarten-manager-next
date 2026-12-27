"""Independent protected date journal. Never replace the work-day queue."""
from alembic import op

revision = "20261226_0035_local_personal_daily"
down_revision = "20261226_0034_local_clear_permissions"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE personal_event (
        owner TEXT NOT NULL, position INTEGER NOT NULL, day TEXT NOT NULL,
        plan TEXT NOT NULL, version INTEGER NOT NULL, op TEXT NOT NULL, document TEXT NOT NULL,
        PRIMARY KEY(owner,position), UNIQUE(owner,day,version), UNIQUE(owner,plan,version),
        UNIQUE(owner,op))""")
    op.execute("""CREATE TABLE personal_progress (
        owner TEXT PRIMARY KEY, epoch TEXT NOT NULL, cursor TEXT NOT NULL,
        position INTEGER NOT NULL, more INTEGER NOT NULL)""")
    op.execute("""CREATE TABLE personal_job (
        owner TEXT NOT NULL, day TEXT NOT NULL, op TEXT NOT NULL, plan TEXT,
        baseline INTEGER NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','unknown','confirmed','conflict','failed')),
        receipt TEXT, PRIMARY KEY(owner,op))""")
    op.execute("""CREATE UNIQUE INDEX personal_active ON personal_job(owner,day)
                  WHERE status!='confirmed'""")
    op.execute("""CREATE TABLE personal_input (
        owner TEXT NOT NULL, day TEXT NOT NULL, plan TEXT, baseline INTEGER NOT NULL,
        body TEXT NOT NULL, PRIMARY KEY(owner,day))""")


def downgrade():
    raise RuntimeError("Preserve personal inputs, positions and receipts")
