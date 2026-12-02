"""Tracked X (Twitter) posts per token, with engagement samples over time (hype). Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0020_hype_posts"
down_revision = "0019_pick_story"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    if "hype_posts" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "hype_posts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chain", sa.String(20), nullable=False),
        sa.Column("token_address", sa.String(120), nullable=False),
        sa.Column("tweet_id", sa.String(32), nullable=False, unique=True),
        sa.Column("author", sa.String(60)),
        sa.Column("text", sa.Text()),
        sa.Column("posted_at", TZ),
        sa.Column("likes", sa.Integer()),
        sa.Column("replies", sa.Integer()),
        sa.Column("added_at", TZ, nullable=False),
        sa.Column("last_checked_at", TZ),
        sa.Column("samples", sa.JSON()),
        sa.Column("status", sa.String(12), nullable=False, server_default="ok"),
    )
    op.create_index("ix_hype_posts_token", "hype_posts", ["chain", "token_address"])


def downgrade() -> None:
    op.drop_table("hype_posts")
