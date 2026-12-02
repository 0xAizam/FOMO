"""Wallet-level DEX trades for chains without GMGN data (Elysium), from GeckoTerminal's per-pool trade feed. Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0021_chain_trades"
down_revision = "0020_hype_posts"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    if "chain_trades" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "chain_trades",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("trade_id", sa.String(200), nullable=False, unique=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("pool", sa.String(80), nullable=False),
        sa.Column("token_address", sa.String(120), nullable=False),
        sa.Column("token_symbol", sa.String(60)),
        sa.Column("wallet", sa.String(80), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("amount", sa.Numeric(38, 12)),
        sa.Column("amount_usd", sa.Numeric(20, 6)),
        sa.Column("price_usd", sa.Numeric(38, 18)),
        sa.Column("block", sa.BigInteger()),
        sa.Column("tx_hash", sa.String(80)),
        sa.Column("traded_at", TZ, nullable=False),
    )
    op.create_index("ix_ct_token", "chain_trades", ["chain", "token_address", "traded_at"])
    op.create_index("ix_ct_wallet", "chain_trades", ["chain", "wallet", "traded_at"])


def downgrade() -> None:
    op.drop_table("chain_trades")
