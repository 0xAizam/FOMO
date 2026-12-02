"""Pick post-mortem (why the pick was made, what happened, why it hit its target or stop), stored when the pick closes. Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0019_pick_story"
down_revision = "0018_picks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "picks" in inspector.get_table_names() and "story" not in {c["name"] for c in inspector.get_columns("picks")}:
        op.add_column("picks", sa.Column("story", sa.JSON()))


def downgrade() -> None:
    pass
