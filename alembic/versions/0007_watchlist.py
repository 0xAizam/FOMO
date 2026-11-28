"""The watchlist table was only ever created by ``create_all``; give it a real migration."""

import sqlalchemy as sa
from alembic import op

revision = "0007_watchlist"
down_revision = "0006_smart_money_trades"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "watchlist" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "watchlist",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("address", sa.String(80), nullable=False),
            sa.Column("symbol", sa.String(80)),
            sa.Column("note", sa.Text()),
            sa.Column("payload", sa.JSON()),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint("chain", "address", name="uq_watchlist_chain_address"),
        )


def downgrade() -> None:
    op.drop_table("watchlist")
