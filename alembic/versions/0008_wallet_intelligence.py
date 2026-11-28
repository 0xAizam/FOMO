"""Wallet Intelligence tables (phase 1): wallets, wallet_trades, wallet_snapshots, wallet_positions,
token_meta, early_entries, wallet_performance. Additive only; every object is created only if missing."""

import sqlalchemy as sa
from alembic import op

revision = "0008_wallet_intelligence"
down_revision = "0007_watchlist"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def _create(name: str, *items) -> None:
    if name not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(name, *items)


def _index(name: str, table: str, columns: list[str]) -> None:
    op.create_index(name, table, columns, if_not_exists=True)


def upgrade() -> None:
    _create(
        "wallets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("address", sa.String(120), nullable=False),
        sa.Column("name", sa.String(255)),
        sa.Column("tags", sa.JSON()),
        sa.Column("source", sa.String(20), nullable=False, server_default="smartmoney"),
        sa.Column("tracked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("first_seen_at", TZ, server_default=sa.func.now(), nullable=False),
        sa.Column("last_seen_at", TZ),
        sa.Column("last_trade_at", TZ),
        sa.Column("funded_by", sa.String(120)),
        sa.Column("created_on_chain_at", TZ),
        sa.Column("last_profits_sync_at", TZ),
        sa.Column("last_stats_sync_at", TZ),
        sa.Column("last_activity_sync_at", TZ),
        sa.Column("last_holdings_sync_at", TZ),
        sa.Column("history_newest_ts", sa.Integer()),
        sa.Column("history_oldest_ts", sa.Integer()),
        sa.Column("history_complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("activity_cursor", sa.Text()),
        sa.UniqueConstraint("chain", "address", name="uq_wallets_chain_address"),
    )
    _index("ix_wallets_tracked", "wallets", ["tracked"])
    _index("ix_wallets_last_seen", "wallets", ["last_seen_at"])

    _create(
        "wallet_trades",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("trade_key", sa.String(500), nullable=False, unique=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("wallet", sa.String(120), nullable=False),
        sa.Column("token_address", sa.String(120), nullable=False),
        sa.Column("token_symbol", sa.String(100)),
        sa.Column("side", sa.String(20), nullable=False),
        sa.Column("token_amount", sa.Numeric(40, 12)),
        sa.Column("price_usd", sa.Numeric(38, 18)),
        sa.Column("usd_value", sa.Numeric(28, 8)),
        sa.Column("fee_usd", sa.Numeric(28, 8)),
        sa.Column("counterparty", sa.String(120)),
        sa.Column("tx_hash", sa.String(200)),
        sa.Column("launchpad", sa.String(60)),
        sa.Column("source", sa.String(20), nullable=False, server_default="gmgn_activity"),
        sa.Column("traded_at", TZ, nullable=False),
    )
    _index("ix_wt_wallet_time", "wallet_trades", ["chain", "wallet", "traded_at"])
    _index("ix_wt_token_time", "wallet_trades", ["chain", "token_address", "traded_at"])

    _create(
        "wallet_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("wallet", sa.String(120), nullable=False),
        sa.Column("captured_at", TZ, nullable=False),
        sa.Column("period", sa.String(8), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("realized_profit_usd", sa.Numeric(28, 8)),
        sa.Column("realized_cost_usd", sa.Numeric(28, 8)),
        sa.Column("unrealized_profit_usd", sa.Numeric(28, 8)),
        sa.Column("total_profit_usd", sa.Numeric(28, 8)),
        sa.Column("total_cost_usd", sa.Numeric(28, 8)),
        sa.Column("buys", sa.Integer()),
        sa.Column("sells", sa.Integer()),
        sa.Column("win_rate", sa.Numeric(8, 6)),
        sa.Column("token_count", sa.Integer()),
        sa.Column("avg_holding_seconds", sa.Integer()),
        sa.Column("raw", sa.JSON()),
        sa.UniqueConstraint("chain", "wallet", "period", "source", "captured_at", name="uq_wallet_snapshot"),
    )
    _index("ix_ws_wallet_period_time", "wallet_snapshots", ["chain", "wallet", "period", "captured_at"])

    _create(
        "wallet_positions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("wallet", sa.String(120), nullable=False),
        sa.Column("token_address", sa.String(120), nullable=False),
        sa.Column("token_symbol", sa.String(100)),
        sa.Column("balance", sa.Numeric(40, 12)),
        sa.Column("usd_value", sa.Numeric(28, 8)),
        sa.Column("bought_cost_usd", sa.Numeric(28, 8)),
        sa.Column("sold_income_usd", sa.Numeric(28, 8)),
        sa.Column("realized_profit_usd", sa.Numeric(28, 8)),
        sa.Column("unrealized_profit_usd", sa.Numeric(28, 8)),
        sa.Column("total_profit_usd", sa.Numeric(28, 8)),
        sa.Column("buys", sa.Integer()),
        sa.Column("sells", sa.Integer()),
        sa.Column("start_holding_at", TZ),
        sa.Column("end_holding_at", TZ),
        sa.Column("updated_at", TZ, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("chain", "wallet", "token_address", name="uq_wallet_position"),
    )
    _index("ix_wp_wallet", "wallet_positions", ["chain", "wallet"])

    _create(
        "token_meta",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("address", sa.String(120), nullable=False),
        sa.Column("symbol", sa.String(100)),
        sa.Column("name", sa.String(255)),
        sa.Column("created_at", TZ),
        sa.Column("first_seen_at", TZ, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TZ, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("chain", "address", name="uq_token_meta"),
    )

    _create(
        "early_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("wallet", sa.String(120), nullable=False),
        sa.Column("token_address", sa.String(120), nullable=False),
        sa.Column("token_symbol", sa.String(100)),
        sa.Column("token_created_at", TZ),
        sa.Column("event_at", TZ, nullable=False),
        sa.Column("delay_seconds", sa.Integer()),
        sa.Column("price_usd", sa.Numeric(38, 18)),
        sa.Column("usd_size", sa.Numeric(28, 8)),
        sa.Column("price_1h", sa.Numeric(38, 18)),
        sa.Column("price_6h", sa.Numeric(38, 18)),
        sa.Column("price_24h", sa.Numeric(38, 18)),
        sa.Column("max_price_after", sa.Numeric(38, 18)),
        sa.Column("min_price_after", sa.Numeric(38, 18)),
        sa.Column("evaluated_through", TZ),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("score", sa.Numeric(6, 2)),
        sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TZ, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("kind", "chain", "wallet", "token_address", "event_at", name="uq_early_entry"),
    )
    _index("ix_ee_wallet", "early_entries", ["chain", "wallet", "event_at"])
    _index("ix_ee_token", "early_entries", ["chain", "token_address"])
    _index("ix_ee_status", "early_entries", ["status"])

    _create(
        "wallet_performance",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("wallet", sa.String(120), nullable=False),
        sa.Column("window", sa.String(8), nullable=False),
        sa.Column("computed_on", sa.String(10), nullable=False),
        sa.Column("computed_at", TZ, nullable=False),
        sa.Column("reliability", sa.String(15), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("coverage", sa.JSON(), nullable=False),
        sa.UniqueConstraint("chain", "wallet", "window", "computed_on", name="uq_wallet_performance_day"),
    )
    _index("ix_wperf_wallet", "wallet_performance", ["chain", "wallet", "window", "computed_at"])


def downgrade() -> None:
    for name in ("wallet_performance", "early_entries", "token_meta", "wallet_positions",
                 "wallet_snapshots", "wallet_trades", "wallets"):
        if name in sa.inspect(op.get_bind()).get_table_names():
            op.drop_table(name)
