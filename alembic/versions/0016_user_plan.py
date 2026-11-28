"""Round 2 (4): account plan (free / premium) for usage limits. Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0016_user_plan"
down_revision = "0015_bot_alert_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "users" in inspector.get_table_names() and "plan" not in {c["name"] for c in inspector.get_columns("users")}:
        op.add_column("users", sa.Column("plan", sa.String(10), nullable=False, server_default="free"))


def downgrade() -> None:
    pass
