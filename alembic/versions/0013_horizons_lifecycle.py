"""Round 2 (1): 15-minute early-entry horizon, 15m / 7d signal horizons with the context stored at signal time,
and the token lifecycle history. Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0013_horizons_lifecycle"
down_revision = "0012_accounts"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)
PRICE = sa.Numeric(38, 18)


def _add(table: str, name: str, column: sa.Column) -> None:
    inspector = sa.inspect(op.get_bind())
    if table in inspector.get_table_names() and name not in {c["name"] for c in inspector.get_columns(table)}:
        op.add_column(table, column)


def upgrade() -> None:
    _add("early_entries", "price_15m", sa.Column("price_15m", PRICE))
    for name, column in (
        ("price_15m", sa.Column("price_15m", PRICE)), ("price_7d", sa.Column("price_7d", PRICE)),
        ("liquidity_usd", sa.Column("liquidity_usd", sa.Numeric(28, 6))), ("market_cap_usd", sa.Column("market_cap_usd", sa.Numeric(28, 6))),
        ("risk_score", sa.Column("risk_score", sa.Numeric(6, 2))), ("wallets", sa.Column("wallets", sa.JSON())),
        ("data_sources", sa.Column("data_sources", sa.JSON())),
    ):
        _add("signals", name, column)
    if "token_lifecycle_events" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "token_lifecycle_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("token_address", sa.String(120), nullable=False),
            sa.Column("token_symbol", sa.String(100)),
            sa.Column("stage", sa.String(30), nullable=False),
            sa.Column("previous_stage", sa.String(30)),
            sa.Column("confidence", sa.String(10), nullable=False),
            sa.Column("evidence", sa.JSON()),
            sa.Column("at", TZ, nullable=False),
        )
    op.create_index("ix_tle_token", "token_lifecycle_events", ["chain", "token_address", "at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table("token_lifecycle_events")
