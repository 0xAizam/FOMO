"""Wallet clusters (phase 2): wallet_clusters and wallet_cluster_members. Additive; created only if missing."""

import sqlalchemy as sa
from alembic import op

revision = "0009_wallet_clusters"
down_revision = "0008_wallet_intelligence"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "wallet_clusters" not in tables:
        op.create_table(
            "wallet_clusters",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("key", sa.String(24), nullable=False),
            sa.Column("size", sa.Integer(), nullable=False),
            sa.Column("confidence", sa.String(10), nullable=False),
            sa.Column("evidence", sa.JSON()),
            sa.Column("computed_at", TZ, nullable=False),
            sa.UniqueConstraint("chain", "key", name="uq_wallet_cluster_key"),
        )
    op.create_index("ix_wc_chain", "wallet_clusters", ["chain"], if_not_exists=True)
    if "wallet_cluster_members" not in tables:
        op.create_table(
            "wallet_cluster_members",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("cluster_id", sa.Integer(), nullable=False),
            sa.Column("chain", sa.String(20), nullable=False),
            sa.Column("wallet", sa.String(120), nullable=False),
            sa.UniqueConstraint("chain", "wallet", name="uq_wallet_cluster_member"),
        )
    op.create_index("ix_wcm_cluster", "wallet_cluster_members", ["cluster_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table("wallet_cluster_members")
    op.drop_table("wallet_clusters")
