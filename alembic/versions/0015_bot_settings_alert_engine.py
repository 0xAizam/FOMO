"""Round 2 (3): per-bot settings, alert priority / cooldown, and the delivery history (status, retries, errors). Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0015_bot_alert_engine"
down_revision = "0014_discovery_user_data"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def _add(table: str, column: sa.Column) -> None:
    inspector = sa.inspect(op.get_bind())
    if table in inspector.get_table_names() and column.name not in {c["name"] for c in inspector.get_columns(table)}:
        op.add_column(table, column)


def upgrade() -> None:
    _add("bots", sa.Column("settings", sa.JSON()))
    _add("alert_rules", sa.Column("priority", sa.String(8), nullable=False, server_default="normal"))
    _add("alert_rules", sa.Column("cooldown_minutes", sa.Integer(), nullable=False, server_default="0"))
    _add("alert_deliveries", sa.Column("status", sa.String(10), nullable=False, server_default="sent"))
    _add("alert_deliveries", sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"))
    _add("alert_deliveries", sa.Column("last_error", sa.String(300)))
    _add("alert_deliveries", sa.Column("next_retry_at", TZ))
    _add("alert_deliveries", sa.Column("subject", sa.String(160)))
    _add("alert_deliveries", sa.Column("kind", sa.String(30)))
    _add("alert_deliveries", sa.Column("priority", sa.String(8)))
    _add("alert_deliveries", sa.Column("text", sa.Text()))
    op.create_index("ix_alert_deliveries_status", "alert_deliveries", ["status", "next_retry_at"], if_not_exists=True)


def downgrade() -> None:
    pass  # additive columns are kept
