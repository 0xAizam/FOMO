"""Round 2 (2): per-user saved filters and favourite tokens. Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0014_discovery_user_data"
down_revision = "0013_horizons_lifecycle"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "saved_filters" not in tables:
        op.create_table(
            "saved_filters",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("owner_user_id", sa.Integer()),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("params", sa.JSON(), nullable=False),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
        )
    op.create_index("ix_saved_filters_owner", "saved_filters", ["owner_user_id"], if_not_exists=True)
    if "favorite_tokens" not in tables:
        op.create_table(
            "favorite_tokens",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("owner_user_id", sa.Integer()),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("address", sa.String(120), nullable=False),
            sa.Column("symbol", sa.String(100)),
            sa.Column("note", sa.String(300)),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
        )
    op.create_index("ix_favorites_owner", "favorite_tokens", ["owner_user_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table("favorite_tokens")
    op.drop_table("saved_filters")
