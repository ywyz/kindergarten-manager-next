"""Verified term manifests and independently committed private objects."""
from alembic import op

revision = "20261226_0033_local_offline_materials"
down_revision = "20261226_0032_local_copy_preferences"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE copy_manifest (
        owner TEXT NOT NULL, term TEXT NOT NULL, current_term INTEGER NOT NULL,
        document TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(owner,term))""")
    op.execute("""CREATE TABLE copy_material (
        owner TEXT NOT NULL, term TEXT NOT NULL, item TEXT NOT NULL,
        digest TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(owner,term,item,digest))""")


def downgrade():
    raise RuntimeError("Preserve offline materials")
