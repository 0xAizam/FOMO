"""Accounts (phase 5): users, auth_tokens, audit_log and bots.owner_user_id (tenant ownership). Additive only."""

import sqlalchemy as sa
from alembic import op

revision = "0012_accounts"
down_revision = "0011_bot_platform"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = inspector.get_table_names()
    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("username", sa.String(32), nullable=False, unique=True),
            sa.Column("password_hash", sa.String(300), nullable=False),
            sa.Column("role", sa.String(10), nullable=False, server_default="user"),
            sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("failed_logins", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("locked_until", TZ),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
            sa.Column("last_login_at", TZ),
        )
    if "auth_tokens" not in tables:
        op.create_table(
            "auth_tokens",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(10), nullable=False),
            sa.Column("name", sa.String(80)),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("created_at", TZ, server_default=sa.func.now(), nullable=False),
            sa.Column("expires_at", TZ),
            sa.Column("last_used_at", TZ),
            sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    op.create_index("ix_auth_tokens_user", "auth_tokens", ["user_id"], if_not_exists=True)
    if "audit_log" not in tables:
        op.create_table(
            "audit_log",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("at", TZ, nullable=False),
            sa.Column("actor", sa.String(40), nullable=False),
            sa.Column("action", sa.String(40), nullable=False),
            sa.Column("target", sa.String(120)),
            sa.Column("ip", sa.String(64)),
            sa.Column("detail", sa.String(300)),
        )
    op.create_index("ix_audit_at", "audit_log", ["at"], if_not_exists=True)
    if "bots" in tables and "owner_user_id" not in {c["name"] for c in inspector.get_columns("bots")}:
        op.add_column("bots", sa.Column("owner_user_id", sa.Integer()))


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("auth_tokens")
    op.drop_table("users")
