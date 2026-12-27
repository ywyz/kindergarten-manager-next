"""Device choices and downloaded material, independent of the manual profile."""
from alembic import op

revision = "20261226_0032_local_copy_preferences"
down_revision = "20261226_0031_local_pending_delivery"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE copy_choice (
        owner TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('auto','manual','local')),
        revision INTEGER NOT NULL CHECK(revision>0))""")
    op.execute("""CREATE TABLE copy_received (
        scope TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL,
        content_fp TEXT NOT NULL, received_at INTEGER NOT NULL)""")
    op.execute("""CREATE TABLE copy_lease (
        id INTEGER PRIMARY KEY CHECK(id=1), sealed BLOB NOT NULL)""")
    op.execute("""CREATE TABLE copy_input (
        scope TEXT PRIMARY KEY, expected INTEGER NOT NULL, baseline INTEGER NOT NULL,
        body TEXT NOT NULL)""")


def downgrade():
    raise RuntimeError("Preserve device choices and unsent material")
