"""Frozen baseline: the original FOMO tables.

This revision used to call ``Base.metadata.create_all`` with the CURRENT models, which silently
created every later table/column too and made the following revisions fail on a fresh database
("duplicate column name"). It now creates only the original tables, with explicit definitions, and
only when they are missing - so databases that were created by the old ``create_all`` startup keep
working. Later revisions add everything else, each one guarded.
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def _missing(name: str) -> bool:
    return name not in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _missing("traders"):
        op.create_table(
            "traders",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("platform", sa.String(50), nullable=False),
            sa.Column("platform_trader_id", sa.String(255), nullable=False),
            sa.Column("username", sa.String(255)),
            sa.Column("display_name", sa.String(255)),
            sa.Column("profile_url", sa.Text()),
            sa.Column("wallet_address", sa.String(255)),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True)),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.UniqueConstraint("platform", "platform_trader_id"),
        )
    if _missing("trader_snapshots"):
        op.create_table(
            "trader_snapshots",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("trader_id", sa.Integer(), sa.ForeignKey("traders.id", ondelete="CASCADE"), nullable=False),
            sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("rank", sa.Integer()),
            sa.Column("pnl", sa.Numeric(20, 6)),
            sa.Column("roi", sa.Numeric(20, 6)),
            sa.Column("volume", sa.Numeric(20, 6)),
            sa.Column("follower_count", sa.Integer()),
            sa.Column("total_trades", sa.Integer()),
            sa.Column("wins", sa.Integer()),
            sa.Column("losses", sa.Integer()),
            sa.UniqueConstraint("trader_id", "captured_at"),
        )
    if _missing("trades"):
        op.create_table(
            "trades",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("trader_id", sa.Integer(), sa.ForeignKey("traders.id", ondelete="CASCADE"), nullable=False),
            sa.Column("platform_trade_id", sa.String(255)),
            sa.Column("token_symbol", sa.String(100)),
            sa.Column("token_address", sa.String(255)),
            sa.Column("chain", sa.String(100)),
            sa.Column("side", sa.String(20)),
            sa.Column("size_usd", sa.Numeric(20, 6)),
            sa.Column("price", sa.Numeric(20, 6)),
            sa.Column("market_cap", sa.Numeric(20, 6)),
            sa.Column("executed_at", sa.DateTime(timezone=True)),
            sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("trader_id", "platform_trade_id"),
        )
    if _missing("trader_scores"):
        op.create_table(
            "trader_scores",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("trader_id", sa.Integer(), sa.ForeignKey("traders.id", ondelete="CASCADE"), nullable=False),
            sa.Column("calculated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consistency_score", sa.Numeric(6, 2)),
            sa.Column("win_rate_score", sa.Numeric(6, 2)),
            sa.Column("risk_adjusted_score", sa.Numeric(6, 2)),
            sa.Column("early_entry_score", sa.Numeric(6, 2)),
            sa.Column("trade_quality_score", sa.Numeric(6, 2)),
            sa.Column("activity_score", sa.Numeric(6, 2)),
            sa.Column("whale_score", sa.Numeric(6, 2)),
            sa.Column("score_confidence", sa.Numeric(6, 2)),
            sa.Column("classification", sa.String(40)),
        )
    if _missing("alerts"):
        op.create_table(
            "alerts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("trader_id", sa.Integer(), sa.ForeignKey("traders.id", ondelete="SET NULL")),
            sa.Column("alert_type", sa.String(80), nullable=False),
            sa.Column("event_key", sa.String(255), nullable=False, unique=True),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("sent_at", sa.DateTime(timezone=True)),
        )


def downgrade() -> None:
    # Only the tables this revision owns; later revisions drop their own objects first.
    for name in ("alerts", "trader_scores", "trades", "trader_snapshots", "traders"):
        if not _missing(name):
            op.drop_table(name)
