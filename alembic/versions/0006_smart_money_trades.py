import sqlalchemy as sa
from alembic import op

revision = "0006_smart_money_trades"
down_revision = "0005_trader_wallets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "smart_money_trades" not in tables:
        op.create_table(
            "smart_money_trades",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("trade_key", sa.String(400), nullable=False, unique=True),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("source", sa.String(20), nullable=False),
            sa.Column("wallet", sa.String(120), nullable=False),
            sa.Column("wallet_name", sa.String(255)),
            sa.Column("wallet_tags", sa.JSON()),
            sa.Column("side", sa.String(10), nullable=False),
            sa.Column("token_address", sa.String(120), nullable=False),
            sa.Column("token_symbol", sa.String(100)),
            sa.Column("launchpad", sa.String(60)),
            sa.Column("amount_usd", sa.Numeric(20, 6)),
            sa.Column("price_usd", sa.Numeric(30, 12)),
            sa.Column("buy_cost_usd", sa.Numeric(20, 6)),
            sa.Column("is_open_or_close", sa.Integer()),
            sa.Column("tx_hash", sa.String(200)),
            sa.Column("traded_at", sa.DateTime(timezone=True), nullable=False),
        )
    op.create_index("ix_smt_chain_traded", "smart_money_trades", ["chain", "traded_at"], if_not_exists=True)
    op.create_index("ix_smt_token", "smart_money_trades", ["chain", "token_address", "traded_at"], if_not_exists=True)
    if "feed_snapshots" not in tables:
        op.create_table(
            "feed_snapshots",
            sa.Column("key", sa.String(80), primary_key=True),
            sa.Column("payload", sa.JSON()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        )


def downgrade() -> None:
    op.drop_table("feed_snapshots")
    op.drop_table("smart_money_trades")
