"""Round 3: the good-traders database (trader_positions, trader_profiles), token history snapshots (token_snapshots) and
per-user notification preferences (bot_users.prefs). Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0017_trader_db_history"
down_revision = "0016_user_plan"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = inspector.get_table_names()
    if "trader_positions" not in tables:
        op.create_table(
            "trader_positions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("wallet", sa.String(120), nullable=False),
            sa.Column("token_address", sa.String(120), nullable=False),
            sa.Column("token_symbol", sa.String(100)),
            sa.Column("opened_at", TZ, nullable=False),
            sa.Column("closed_at", TZ, nullable=False),
            sa.Column("cost_usd", sa.Numeric(28, 8)),
            sa.Column("proceeds_usd", sa.Numeric(28, 8)),
            sa.Column("pnl_usd", sa.Numeric(28, 8)),
            sa.Column("roi", sa.Numeric(18, 6)),
            sa.Column("hold_seconds", sa.Integer()),
            sa.Column("entry_price", sa.Numeric(38, 18)),
            sa.Column("exit_price", sa.Numeric(38, 18)),
            sa.Column("peak_after_entry", sa.Numeric(38, 18)),
            sa.Column("min_after_exit", sa.Numeric(38, 18)),
            sa.Column("price_points", sa.Integer()),
            sa.Column("outcome_source", sa.String(20)),
            sa.Column("pre_pump", sa.Boolean()),
            sa.Column("pre_dump_exit", sa.Boolean()),
            sa.Column("capture_ratio", sa.Numeric(10, 4)),
            sa.Column("evaluated_at", TZ),
            sa.UniqueConstraint("chain", "wallet", "token_address", "opened_at", name="uq_trader_position"),
        )
    op.create_index("ix_tp_wallet", "trader_positions", ["chain", "wallet", "closed_at"], if_not_exists=True)
    if "trader_profiles" not in tables:
        op.create_table(
            "trader_profiles",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("wallet", sa.String(120), nullable=False),
            sa.Column("computed_on", sa.String(10), nullable=False),
            sa.Column("computed_at", TZ, nullable=False),
            sa.Column("score", sa.Numeric(6, 2)),
            sa.Column("qualifies", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("positions", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("metrics", sa.JSON()),
            sa.UniqueConstraint("chain", "wallet", "computed_on", name="uq_trader_profile_day"),
        )
    op.create_index("ix_tprof_score", "trader_profiles", ["computed_on", "score"], if_not_exists=True)
    if "token_snapshots" not in tables:
        op.create_table(
            "token_snapshots",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("token_address", sa.String(120), nullable=False),
            sa.Column("at", TZ, nullable=False),
            sa.Column("price_usd", sa.Numeric(38, 18)),
            sa.Column("market_cap_usd", sa.Numeric(28, 6)),
            sa.Column("liquidity_usd", sa.Numeric(28, 6)),
            sa.Column("volume_usd", sa.Numeric(28, 6)),
            sa.Column("holders", sa.Integer()),
            sa.Column("source", sa.String(20)),
        )
    op.create_index("ix_ts_token", "token_snapshots", ["chain", "token_address", "at"], if_not_exists=True)
    if "bot_users" in tables and "prefs" not in {c["name"] for c in inspector.get_columns("bot_users")}:
        op.add_column("bot_users", sa.Column("prefs", sa.JSON()))


def downgrade() -> None:
    pass
