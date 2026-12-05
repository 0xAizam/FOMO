"""Index on (chain, lower(token_address)) of smart_money_trades: every token lookup compares the lower-cased address and scanned the whole
table (170k rows), which kept the worker's signal scan busy for 20+ minutes. Additive only."""

from alembic import op

revision = "0022_smt_token_lower"
down_revision = "0021_chain_trades"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # An expression index: it is not declared on the model (SQLAlchemy cannot reflect it back), so it exists through this migration only.
    op.execute("CREATE INDEX IF NOT EXISTS ix_smt_token_lower ON smart_money_trades (chain, lower(token_address))")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_smt_token_lower")
