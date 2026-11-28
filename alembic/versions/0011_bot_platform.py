"""Telegram platform (phase 4): bots (encrypted tokens), bot_users (whitelist with level + expiry),
alert_rules and alert_deliveries. Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0011_bot_platform"
down_revision = "0010_signals"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "bots" not in tables:
        op.create_table(
            "bots",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("token_encrypted", sa.Text(), nullable=False),
            sa.Column("token_fingerprint", sa.String(64), nullable=False, unique=True),
            sa.Column("telegram_id", sa.BigInteger()),
            sa.Column("username", sa.String(80)),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("last_error", sa.String(300)),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", TZ, server_default=sa.func.now(), nullable=False),
        )
    if "bot_users" not in tables:
        op.create_table(
            "bot_users",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("bot_id", sa.Integer(), nullable=False),
            sa.Column("username", sa.String(64)),
            sa.Column("telegram_user_id", sa.BigInteger()),
            sa.Column("chat_id", sa.BigInteger()),
            sa.Column("level", sa.String(10), nullable=False, server_default="viewer"),
            sa.Column("expires_at", TZ),
            sa.Column("muted", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
            sa.Column("last_seen_at", TZ),
            sa.UniqueConstraint("bot_id", "username", name="uq_bot_user_name"),
        )
    op.create_index("ix_bot_users_bot", "bot_users", ["bot_id"], if_not_exists=True)
    if "alert_rules" not in tables:
        op.create_table(
            "alert_rules",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("bot_id", sa.Integer(), nullable=False),
            sa.Column("bot_user_id", sa.Integer()),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("kind", sa.String(30), nullable=False),
            sa.Column("params", sa.JSON()),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
        )
    op.create_index("ix_alert_rules_bot", "alert_rules", ["bot_id"], if_not_exists=True)
    if "alert_deliveries" not in tables:
        op.create_table(
            "alert_deliveries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("rule_id", sa.Integer(), nullable=False),
            sa.Column("bot_user_id", sa.Integer(), nullable=False),
            sa.Column("dedupe_key", sa.String(200), nullable=False),
            sa.Column("sent_at", TZ, nullable=False),
            sa.UniqueConstraint("rule_id", "bot_user_id", "dedupe_key", name="uq_alert_delivery"),
        )


def downgrade() -> None:
    for table in ("alert_deliveries", "alert_rules", "bot_users", "bots"):
        op.drop_table(table)
