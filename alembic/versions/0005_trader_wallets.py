import sqlalchemy as sa
from alembic import op

revision = "0005_trader_wallets"
down_revision = "0004_snapshot_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("traders")}
    if "wallets" not in columns:  # databases created by the old create_all startup already have it
        op.add_column("traders", sa.Column("wallets", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("traders", "wallets")
