"""Signal intelligence (phase 3): signals (stored consensus signals and what happened after them). Additive."""

import sqlalchemy as sa
from alembic import op

revision = "0010_signals"
down_revision = "0009_wallet_clusters"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    if "signals" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "signals",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("signal_key", sa.String(300), nullable=False, unique=True),
            sa.Column("kind", sa.String(20), nullable=False, server_default="consensus"),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("token_address", sa.String(120), nullable=False),
            sa.Column("token_symbol", sa.String(100)),
            sa.Column("detected_at", TZ, nullable=False),
            sa.Column("level", sa.String(15), nullable=False),
            sa.Column("score", sa.Numeric(6, 2), nullable=False),
            sa.Column("independent_buyers", sa.Integer(), nullable=False),
            sa.Column("entry_price", sa.Numeric(38, 18)),
            sa.Column("entry_price_at", TZ),
            sa.Column("price_1h", sa.Numeric(38, 18)),
            sa.Column("price_6h", sa.Numeric(38, 18)),
            sa.Column("price_24h", sa.Numeric(38, 18)),
            sa.Column("max_price_after", sa.Numeric(38, 18)),
            sa.Column("min_price_after", sa.Numeric(38, 18)),
            sa.Column("evaluated_through", TZ),
            sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
            sa.Column("payload", sa.JSON()),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", TZ, server_default=sa.func.now(), nullable=False),
        )
    op.create_index("ix_signals_token", "signals", ["chain", "token_address", "detected_at"], if_not_exists=True)
    op.create_index("ix_signals_detected", "signals", ["detected_at"], if_not_exists=True)
    op.create_index("ix_signals_status", "signals", ["status"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table("signals")
