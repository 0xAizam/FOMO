"""Token picks with targets, stop, frozen evidence and the result of each pick (learning input). Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0018_picks"
down_revision = "0017_trader_db_history"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    if "picks" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "picks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("token_address", sa.String(120), nullable=False),
        sa.Column("token_symbol", sa.String(100)),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("score", sa.Numeric(6, 2), nullable=False),
        sa.Column("entry_price", sa.Numeric(38, 18), nullable=False),
        sa.Column("target1", sa.Numeric(38, 18), nullable=False),
        sa.Column("target2", sa.Numeric(38, 18), nullable=False),
        sa.Column("stop", sa.Numeric(38, 18), nullable=False),
        sa.Column("horizon_hours", sa.Integer(), nullable=False, server_default="48"),
        sa.Column("status", sa.String(10), nullable=False, server_default="open"),
        sa.Column("result", sa.String(10)),
        sa.Column("win", sa.Boolean()),
        sa.Column("realised_return", sa.Numeric(10, 4)),
        sa.Column("max_price", sa.Numeric(38, 18)),
        sa.Column("min_price", sa.Numeric(38, 18)),
        sa.Column("final_price", sa.Numeric(38, 18)),
        sa.Column("closed_at", TZ),
        sa.Column("evaluated_through", TZ),
        sa.Column("features", sa.JSON()),
        sa.Column("contributions", sa.JSON()),
        sa.Column("reasons", sa.JSON()),
        sa.Column("lesson", sa.JSON()),
        sa.Column("model_version", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_picks_token", "picks", ["chain", "token_address", "created_at"])
    op.create_index("ix_picks_status", "picks", ["status"])


def downgrade() -> None:
    op.drop_table("picks")
